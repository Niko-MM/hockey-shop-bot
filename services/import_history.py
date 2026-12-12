"""История импорта прайса: снимок партий и откат. Сессию не коммитит."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from db.shop_models import ImportHistory, ShopBatch, ShopReservation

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
    ) -> ImportHistory:
        """Пишет снимок и оставляет пять самых свежих записей.

        Свежесть: created_at по убыванию, при равенстве — id по убыванию.
        Партия из created_batch_ids в updated_batches не дублируется.
        """
        created, updated = _snapshot_parts(created_batch_ids, updated_batches)
        history = ImportHistory(
            applied_by=applied_by,
            sheet_name=sheet_name.strip()[:128],
            summary=summary[:256],
            snapshot_json=json.dumps(
                {"created_batch_ids": created, "updated_batches": updated},
                ensure_ascii=False,
            ),
        )
        self._session.add(history)
        await self._session.flush()
        await self._drop_oldest()
        return history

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

        Новую партию не удаляет: остаток становится max(0, забронировано).
        У изменённой возвращает old_price и остаток max(old_qty, забронировано),
        чтобы waiting/active не остались без штук.

        restored_batches — сколько партий нашлось и записано.
        protected_reservations — сколько броней active/waiting удержали остаток
        выше значения из снимка.
        """
        history = await self.get_by_id(history_id)
        if history is None or history.reverted_at is not None:
            raise ValueError(_NOT_REVERTABLE)

        created, updated = _load_snapshot(history.snapshot_json)
        batch_ids = created + [item["batch_id"] for item in updated]
        batches = await self._batches(batch_ids)
        holding = await self._holding(batch_ids)

        restored = 0
        protected = 0
        for batch_id in created:
            batch = batches.get(batch_id)
            if batch is None:
                continue
            rows, pieces = holding.get(batch_id, (0, 0))
            _put_remaining(batch, max(0, pieces))
            restored += 1
            if pieces > 0:
                protected += rows

        for item in updated:
            batch = batches.get(item["batch_id"])
            if batch is None:
                continue
            rows, pieces = holding.get(item["batch_id"], (0, 0))
            old_qty = item["old_qty"]
            _put_remaining(batch, max(old_qty, pieces))
            batch.sell_price = Decimal(item["old_price"])
            restored += 1
            if pieces > old_qty:
                protected += rows

        history.reverted_at = datetime.now(timezone.utc)
        await self._session.flush()
        return {
            "restored_batches": restored,
            "protected_reservations": protected,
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

    async def _holding(self, batch_ids: list[int]) -> dict[int, tuple[int, int]]:
        """batch_id → (число броней active/waiting, сумма штук)."""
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
                ShopReservation.status.in_(_HOLDING_STATUSES),
            )
            .group_by(ShopReservation.batch_id)
        )
        return {
            int(batch_id): (int(count), int(pieces))
            for batch_id, count, pieces in rows.all()
        }


def _put_remaining(batch: ShopBatch, quantity: int) -> None:
    """Пишет остаток. Выше прихода поднимает приход, иначе проверка таблицы не пропустит откат."""
    if quantity > batch.quantity_in:
        batch.quantity_in = quantity
    batch.remaining_quantity = quantity


def _snapshot_parts(
    created_batch_ids: list[int],
    updated_batches: list[dict[str, int]],
) -> tuple[list[int], list[dict[str, int]]]:
    """Убирает повторы. Созданная партия не попадает в список изменённых."""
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
        updated.append(
            {
                "batch_id": batch_id,
                "old_qty": int(item["old_qty"]),
                "old_price": int(item["old_price"]),
            }
        )
    return created, updated


def _load_snapshot(raw: str) -> tuple[list[int], list[dict[str, int]]]:
    try:
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise TypeError
        created, updated = _snapshot_parts(
            list(data.get("created_batch_ids") or []),
            list(data.get("updated_batches") or []),
        )
    except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
        raise ValueError(_BROKEN_SNAPSHOT) from exc
    return created, updated

