"""История импорта прайса: снимок партий и откат. Сессию не коммитит."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from db.shop_models import ImportHistory, ShopBatch, ShopReservation, Variant, VariantValue

# В задании отката — active и waiting. В этой базе остаток держит только waiting.
_HOLDING_STATUSES = ("active", "waiting")
_HISTORY_LIMIT = 5
_NOT_REVERTABLE = "Импорт уже отменён или не найден"
_BROKEN_SNAPSHOT = "Снимок импорта повреждён"


class ImportHistoryService:
    """Последние пять импортов и откат одного. flush без commit — как у репозиториев."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def record_import(
        self,
        applied_by: int,
        sheet_name: str,
        summary: str,
        created_batch_ids: list[int],
        updated_batches: list[dict[str, int]],
        mode: str = "sync",
        added_batches: list[dict] | None = None,
    ) -> ImportHistory:
        """Пишет снимок v2 и оставляет пять самых свежих записей.

        Свежесть: created_at по убыванию, при равенстве — id по убыванию.
        Партия из created_batch_ids в updated_batches и added_batches не дублируется.
        new_qty, new_price и added_batches можно не передавать.
        """
        created, updated, added = _snapshot_parts(
            created_batch_ids,
            updated_batches,
            added_batches,
        )
        history = ImportHistory(
            applied_by=applied_by,
            sheet_name=sheet_name.strip()[:128],
            summary=summary[:256],
            snapshot_json=json.dumps(
                {
                    "version": 2,
                    "mode": mode,
                    "created_batch_ids": created,
                    "updated_batches": updated,
                    "added_batches": added,
                },
                ensure_ascii=False,
            ),
        )
        self._session.add(history)
        await self._session.flush()
        await self._drop_oldest()
        return history

    async def record_supply(
        self,
        applied_by: int,
        sheet_name: str,
        summary: str,
        created_batch_ids: list[int],
        added_batches: list[dict],
    ) -> ImportHistory:
        """Пишет поступление тем же снимком v2, с mode supply.

        Новые партии лежат в created_batch_ids, прибавка к старым — в added_batches.
        updated_batches пуст: поступление не заменяет остаток, а добавляет qty.
        """
        return await self.record_import(
            applied_by,
            sheet_name,
            summary,
            created_batch_ids,
            [],
            mode="supply",
            added_batches=added_batches,
        )

    async def list_recent(self, limit: int = 5) -> list[ImportHistory]:
        """Последние записи: сначала новые. limit — сколько строк отдать."""
        rows = await self._session.scalars(
            select(ImportHistory)
            .order_by(ImportHistory.created_at.desc(), ImportHistory.id.desc())
            .limit(limit)
        )
        return list(rows.all())

    async def get_by_id(self, history_id: int) -> ImportHistory | None:
        """Запись по id. Нет строки — None."""
        return await self._session.scalar(
            select(ImportHistory).where(ImportHistory.id == history_id)
        )

    async def revert_import(self, history_id: int) -> dict[str, int]:
        """Откатывает снимок. Повторный откат и чужой id — ValueError.

        Сначала помечает строку одним UPDATE, пока reverted_at пуст.
        rowcount не 1 — партии не меняются: запись уже отменена или её нет.

        Созданную партию без единой брони удаляет. Если у варианта партий
        не осталось — удаляет и его значения, и сам вариант.
        Бронь любого статуса партию бережёт: остаток становится равен штукам
        в active/waiting.

        У изменённой, если в снимке есть new_qty, снимает дельту импорта
        с текущего остатка: max(забронировано, остаток − (new_qty − old_qty), 0).
        Без new_qty — прежнее max(old_qty, забронировано), так живут снимки v1.
        Цену возвращает в old_price, только если сейчас она всё ещё new_price
        или new_price в снимке нет.

        Поступление (added_batches) снимает qty с текущего остатка и прихода.
        held — только waiting-штуки. Остаток становится max(held, остаток − qty),
        приход — max(приход − qty, новый остаток, 1).
        shortfall копит qty − (старый остаток − новый): сколько штук снять не вышло.
        Созданные партии поступления идут тем же путём, что и созданные синхронизацией.

        restored_batches — сколько партий нашлось и осталось записанным.
        deleted_batches — сколько созданных партий удалено.
        protected_reservations — сколько броней удержали остаток выше формулы снимка.
        Для поступления это waiting-брони.
        shortfall — сколько штук поступления осталось: их держит бронь или остатка меньше qty.
        """
        now = datetime.now(timezone.utc)
        claimed = await self._session.execute(
            update(ImportHistory)
            .where(ImportHistory.id == history_id, ImportHistory.reverted_at.is_(None))
            .values(reverted_at=now)
            .execution_options(synchronize_session=False)
        )
        if claimed.rowcount != 1:
            raise ValueError(_NOT_REVERTABLE)

        history = await self.get_by_id(history_id)
        if history is None:
            raise ValueError(_NOT_REVERTABLE)
        # UPDATE не синхронизирует сессию: уже загруженная строка иначе останется без reverted_at.
        await self._session.refresh(history)

        created, updated, added = _load_snapshot(history.snapshot_json)
        updated_ids = [item["batch_id"] for item in updated]
        added_ids = [item["batch_id"] for item in added]
        batches = await self._batches(created + updated_ids + added_ids)
        holding = await self._holding(created + updated_ids)
        waiting = await self._holding(added_ids, ("waiting",))
        reserved = await self._reserved(created)

        restored = 0
        deleted = 0
        protected = 0
        shortfall = 0
        # Удаление делает flush и гасит атрибуты. Остатки считаем, пока партии ещё в памяти.
        to_delete: list[tuple[ShopBatch, int]] = []
        for batch_id in created:
            batch = batches.get(batch_id)
            if batch is None:
                continue
            rows, pieces = holding.get(batch_id, (0, 0))
            if batch_id not in reserved:
                to_delete.append((batch, batch.variant_id))
                deleted += 1
                continue
            _put_remaining(batch, pieces)
            restored += 1
            if pieces > 0:
                protected += rows

        for item in updated:
            batch = batches.get(item["batch_id"])
            if batch is None:
                continue
            rows, pieces = holding.get(item["batch_id"], (0, 0))
            target, guarded = _updated_remaining(batch, item, pieces)
            _put_remaining(batch, target)
            _restore_price(batch, item)
            restored += 1
            if guarded:
                protected += rows

        for item in added:
            batch = batches.get(item["batch_id"])
            if batch is None:
                continue
            rows, held = waiting.get(item["batch_id"], (0, 0))
            gap, guarded = _rewind_added(batch, item["qty"], held)
            restored += 1
            shortfall += gap
            if guarded:
                protected += rows

        for batch, variant_id in to_delete:
            await self._delete_created(batch, variant_id)
        await self._session.flush()
        return {
            "restored_batches": restored,
            "deleted_batches": deleted,
            "protected_reservations": protected,
            "shortfall": shortfall,
        }

    async def _drop_oldest(self) -> None:
        stale = list(
            (
                await self._session.scalars(
                    select(ImportHistory)
                    .order_by(ImportHistory.created_at.desc(), ImportHistory.id.desc())
                    .offset(_HISTORY_LIMIT)
                )
            ).all()
        )
        for row in stale:
            await self._session.delete(row)
        if stale:
            await self._session.flush()

    async def _batches(self, batch_ids: list[int]) -> dict[int, ShopBatch]:
        if not batch_ids:
            return {}
        rows = await self._session.scalars(
            select(ShopBatch).where(ShopBatch.id.in_(batch_ids))
        )
        return {batch.id: batch for batch in rows.all()}

    async def _holding(
        self,
        batch_ids: list[int],
        statuses: tuple[str, ...] = _HOLDING_STATUSES,
    ) -> dict[int, tuple[int, int]]:
        """batch_id → (число броней, сумма штук). По умолчанию active и waiting."""
        if not batch_ids:
            return {}
        rows = await self._session.execute(
            select(
                ShopReservation.batch_id,
                func.count(ShopReservation.id),
                func.coalesce(func.sum(ShopReservation.quantity), 0),
            )
            .where(
                ShopReservation.batch_id.in_(batch_ids),
                ShopReservation.status.in_(statuses),
            )
            .group_by(ShopReservation.batch_id)
        )
        return {
            int(batch_id): (int(count), int(pieces))
            for batch_id, count, pieces in rows.all()
        }

    async def _reserved(self, batch_ids: list[int]) -> set[int]:
        """Партии, у которых есть бронь любого статуса. Такую созданную не удаляем."""
        if not batch_ids:
            return set()
        rows = await self._session.scalars(
            select(ShopReservation.batch_id)
            .where(ShopReservation.batch_id.in_(batch_ids))
            .distinct()
        )
        return {int(batch_id) for batch_id in rows.all()}

    async def _delete_created(self, batch: ShopBatch, variant_id: int) -> None:
        """Снимает партию. Пустой вариант уходит вместе со своими значениями."""
        await self._session.delete(batch)
        await self._session.flush()
        left = await self._session.scalar(
            select(func.count()).select_from(ShopBatch).where(ShopBatch.variant_id == variant_id)
        )
        if int(left or 0) > 0:
            return
        values = list(
            (
                await self._session.scalars(
                    select(VariantValue).where(VariantValue.variant_id == variant_id)
                )
            ).all()
        )
        for row in values:
            await self._session.delete(row)
        if values:
            await self._session.flush()
        variant = await self._session.get(Variant, variant_id)
        if variant is not None:
            await self._session.delete(variant)


def _put_remaining(batch: ShopBatch, quantity: int) -> None:
    """Пишет остаток. Выше прихода поднимает приход, иначе проверка таблицы не пропустит откат."""
    if quantity > batch.quantity_in:
        batch.quantity_in = quantity
    batch.remaining_quantity = quantity


def _snapshot_parts(
    created_batch_ids: list[int],
    updated_batches: list[dict[str, int]],
    added_batches: list[dict] | None = None,
) -> tuple[list[int], list[dict[str, int]], list[dict[str, int]]]:
    """Убирает повторы. Созданная партия не попадает в изменённые и добавленные.

    new_qty и new_price необязательны: снимок v1 их не хранит.
    """
    created: list[int] = []
    seen: set[int] = set()
    for batch_id in created_batch_ids:
        number = int(batch_id)
        if number in seen:
            continue
        seen.add(number)
        created.append(number)

    updated: list[dict[str, int]] = []
    for item in updated_batches:
        batch_id = int(item["batch_id"])
        if batch_id in seen:
            continue
        seen.add(batch_id)
        updated.append(_copy_updated(item))

    added: list[dict[str, int]] = []
    for item in added_batches or []:
        batch_id = int(item["batch_id"])
        if batch_id in seen:
            continue
        seen.add(batch_id)
        added.append({"batch_id": batch_id, "qty": int(item["qty"])})
    return created, updated, added


def _copy_updated(item: dict[str, int]) -> dict[str, int]:
    copied = {
        "batch_id": int(item["batch_id"]),
        "old_qty": int(item["old_qty"]),
        "old_price": int(item["old_price"]),
    }
    if "new_qty" in item and item["new_qty"] is not None:
        copied["new_qty"] = int(item["new_qty"])
    if "new_price" in item and item["new_price"] is not None:
        copied["new_price"] = int(item["new_price"])
    return copied


def _load_snapshot(raw: str) -> tuple[list[int], list[dict[str, int]], list[dict[str, int]]]:
    """Читает снимок v2 и старый v1 без version, new_qty, new_price и added_batches."""
    try:
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise TypeError
        created, updated, added = _snapshot_parts(
            list(data.get("created_batch_ids") or []),
            list(data.get("updated_batches") or []),
            list(data.get("added_batches") or []),
        )
    except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
        raise ValueError(_BROKEN_SNAPSHOT) from exc
    return created, updated, added


def _rewind_added(batch: ShopBatch, qty: int, held: int) -> tuple[int, bool]:
    """Снимает qty поступления. Возвращает недоснятые штуки и флаг удержания.

    held — waiting-штуки. Остаток не ниже их, приход не ниже остатка и не ниже 1:
    таблица не пускает пустой приход и остаток больше прихода.
    """
    remaining = batch.remaining_quantity
    raw = remaining - qty
    new_remaining = max(held, raw)
    batch.quantity_in = max(batch.quantity_in - qty, new_remaining, 1)
    batch.remaining_quantity = new_remaining
    return qty - (remaining - new_remaining), held > max(raw, 0)


def _updated_remaining(batch: ShopBatch, item: dict[str, int], held: int) -> tuple[int, bool]:
    """Остаток после отката и флаг: бронь удержала его выше формулы снимка.

    Есть new_qty — снимаем дельту импорта с того, что лежит сейчас.
    Нет — ставим old_qty, как в снимке v1.
    """
    if "new_qty" in item:
        raw = batch.remaining_quantity - (item["new_qty"] - item["old_qty"])
        return max(held, raw, 0), held > max(raw, 0)
    return max(item["old_qty"], held), held > item["old_qty"]


def _restore_price(batch: ShopBatch, item: dict[str, int]) -> None:
    """old_price, если цену после импорта не меняли. Без new_price — всегда."""
    if "new_price" in item and int(Decimal(batch.sell_price)) != item["new_price"]:
        return
    batch.sell_price = Decimal(item["old_price"])

