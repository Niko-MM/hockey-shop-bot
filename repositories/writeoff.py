"""Поиск и атомарное списание по номеру. Сессию не коммитит."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Literal, Sequence

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from db.shop_models import (
    AttributeValue,
    Brand,
    Category,
    CategoryAttribute,
    ModelPhoto,
    ProductModel,
    ReservationStatus,
    ShopBatch,
    ShopReservation,
    UsedOrder,
    UsedOrderStatus,
    UsedPhoto,
    UsedStick,
    UsedStickStatus,
    Variant,
    VariantValue,
)
from repositories.orders import OrdersRepository
from services.catalog.display import is_standard, join_visible

_USED_KIND = {"player": "Полевая", "goalie": "Вратарская"}
_USED_GRIP = {"left": "Левый", "right": "Правый"}
_OPEN_USED = frozenset({UsedStickStatus.AVAILABLE, UsedStickStatus.RESERVED})


def parse_number(text: str) -> int | None:
    """«#0012», «0012» и «12» → 12. Пусто, буквы и числа ≤ 0 → None."""
    raw = text.strip().lstrip("#").strip()
    if not raw.isascii() or not raw.isdigit():
        return None
    number = int(raw)
    if number <= 0:
        return None
    return number


@dataclass(frozen=True)
class WriteoffTarget:
    """Что нашлось по номеру.

    price — цена штуки у б/у и партии, сумма у заявки.
    quantity — 1 у б/у, штуки заявки, свободный остаток партии.
    order_id — waiting-заявка б/у или первая бронь каталога; у партии пусто.
    """

    kind: Literal["used", "order", "batch"]
    key: int
    title: str
    lines: tuple[str, ...]
    price: Decimal
    quantity: int
    photo_file_id: str | None
    order_id: int | None = None


@dataclass(frozen=True)
class WriteoffResult:
    """Итог атомарного списания.

    done — строка изменилась. notices — карточки закрытой заявки.
    closed_at — момент закрытия заявки; у свободной б/у его нет.
    text — подпись карточки, здесь остаётся пустой.
    """

    done: bool
    notices: Sequence[object] = ()
    closed_at: datetime | None = None
    text: str = ""


class WriteoffRepository:
    """Поиск и списание по номеру. Сессию не коммитит."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def find(self, n: int) -> WriteoffTarget | None:
        """Б/у в колоде или брони, затем заявка waiting, затем партия со свободным остатком.

        Проданная и списанная б/у не цель: тот же номер может подойти заявке или партии.
        Совпадение с id партии решает этот порядок, а не отдельный запрос.
        """
        used = await self._find_used(n)
        if used is not None:
            return used
        order = await self._find_order(n)
        if order is not None:
            return order
        return await self._find_batch(n)

    async def find_exact(self, kind: str, key: int) -> WriteoffTarget | None:
        """Цель одного вида: used, order или batch. Неизвестный вид — None.

        Приоритет find() здесь не действует: заявка и партия с одним номером
        ищутся отдельно.
        """
        if kind == "used":
            return await self._find_used(key)
        if kind == "order":
            return await self._find_order(key)
        if kind == "batch":
            return await self._find_batch(key)
        return None

    async def apply(self, kind: str, key: int, closed_by: int) -> WriteoffResult:
        """Списывает одну цель. Сессию не коммитит.

        used и available — статус written_off.
        used с waiting-заявкой — закрытие как продажа, её notices в ответе.
        order — продажа по первой waiting-брони с этим order_no.
        batch — минус одна штука, если свободный остаток больше нуля.
        Пустой UPDATE и уже закрытая заявка — done=False.
        """
        if kind == "used":
            return await self._apply_used(key, closed_by)
        if kind == "order":
            return await self._apply_order(key, closed_by)
        if kind == "batch":
            return await self._apply_batch(key)
        return WriteoffResult(done=False)

    async def _apply_used(self, key: int, closed_by: int) -> WriteoffResult:
        updated = await self._session.execute(
            update(UsedStick)
            .where(
                UsedStick.id == key,
                UsedStick.status == UsedStickStatus.AVAILABLE,
            )
            .values(status=UsedStickStatus.WRITTEN_OFF)
        )
        if updated.rowcount == 1:
            return WriteoffResult(done=True)

        order_id = await self._session.scalar(
            select(UsedOrder.id)
            .where(
                UsedOrder.stick_id == key,
                UsedOrder.status == UsedOrderStatus.WAITING,
            )
            .order_by(UsedOrder.id)
            .limit(1)
        )
        if order_id is None:
            return WriteoffResult(done=False)

        closed = await OrdersRepository(self._session).close_used(
            order_id,
            sold=True,
            closed_by=closed_by,
        )
        if closed.already_closed:
            return WriteoffResult(done=False)
        return WriteoffResult(
            done=True,
            notices=tuple(closed.notices),
            closed_at=closed.closed_at,
        )

    async def _apply_order(self, key: int, closed_by: int) -> WriteoffResult:
        first_id = await self._session.scalar(
            select(ShopReservation.id)
            .where(
                ShopReservation.order_no == key,
                ShopReservation.status == ReservationStatus.WAITING,
            )
            .order_by(ShopReservation.id)
            .limit(1)
        )
        if first_id is None:
            return WriteoffResult(done=False)

        closed = await OrdersRepository(self._session).close_reservation(
            first_id,
            sold=True,
            closed_by=closed_by,
        )
        if closed.already_closed:
            return WriteoffResult(done=False)
        return WriteoffResult(
            done=True,
            notices=tuple(closed.notices),
            closed_at=closed.closed_at,
        )

    async def _apply_batch(self, key: int) -> WriteoffResult:
        """Минус одна свободная штука одним UPDATE.

        Условие — остаток больше суммы waiting-броней этой партии.
        """
        held = (
            select(func.coalesce(func.sum(ShopReservation.quantity), 0))
            .where(
                ShopReservation.batch_id == key,
                ShopReservation.status == ReservationStatus.WAITING,
            )
            .scalar_subquery()
        )
        updated = await self._session.execute(
            update(ShopBatch)
            .where(
                ShopBatch.id == key,
                ShopBatch.remaining_quantity - held > 0,
            )
            .values(remaining_quantity=ShopBatch.remaining_quantity - 1)
            .execution_options(synchronize_session=False)
        )
        if updated.rowcount != 1:
            return WriteoffResult(done=False)
        return WriteoffResult(done=True)

    async def _find_used(self, n: int) -> WriteoffTarget | None:
        stick = await self._session.get(UsedStick, n)
        if stick is None or stick.status not in _OPEN_USED:
            return None
        description = stick.description.strip()
        order_id = None
        if stick.status == UsedStickStatus.RESERVED:
            order_id = await self._session.scalar(
                select(UsedOrder.id)
                .where(
                    UsedOrder.stick_id == stick.id,
                    UsedOrder.status == UsedOrderStatus.WAITING,
                )
                .order_by(UsedOrder.id)
                .limit(1)
            )
        photo = await self._session.scalar(
            select(UsedPhoto.file_id)
            .where(UsedPhoto.stick_id == stick.id)
            .order_by(UsedPhoto.position, UsedPhoto.id)
            .limit(1)
        )
        kind = _USED_KIND.get(stick.kind, stick.kind)
        grip = _USED_GRIP.get(stick.grip, stick.grip)
        return WriteoffTarget(
            kind="used",
            key=stick.id,
            title=f"Б/у · {kind} · {grip}",
            lines=(description,) if description else (),
            price=Decimal(stick.price),
            quantity=1,
            photo_file_id=photo,
            order_id=order_id,
        )

    async def _find_order(self, n: int) -> WriteoffTarget | None:
        """Заявка каталога с order_no == n. Текст и фото — как в списке заявок."""
        for view in await OrdersRepository(self._session).waiting():
            if view.kind != "shop" or view.key != n:
                continue
            return WriteoffTarget(
                kind="order",
                key=n,
                title=view.title,
                lines=view.lines,
                price=view.amount,
                quantity=view.quantity,
                photo_file_id=view.photo_file_id,
                order_id=view.order_id,
            )
        return None

    async def _find_batch(self, n: int) -> WriteoffTarget | None:
        row = (
            await self._session.execute(
                select(
                    ShopBatch,
                    Category.name,
                    Brand.name,
                    ProductModel.name,
                    ProductModel.id,
                    Variant.id,
                )
                .join(Variant, Variant.id == ShopBatch.variant_id)
                .join(ProductModel, ProductModel.id == Variant.model_id)
                .join(Category, Category.id == ProductModel.category_id)
                .join(Brand, Brand.id == ProductModel.brand_id)
                .where(ShopBatch.id == n)
            )
        ).one_or_none()
        if row is None:
            return None
        batch, category, brand, model, model_id, variant_id = row
        held = await self._session.scalar(
            select(func.coalesce(func.sum(ShopReservation.quantity), 0)).where(
                ShopReservation.batch_id == batch.id,
                ShopReservation.status == ReservationStatus.WAITING,
            )
        )
        free = batch.remaining_quantity - int(held or 0)
        if free <= 0:
            return None
        return WriteoffTarget(
            kind="batch",
            key=batch.id,
            title=join_visible([category, brand, model]),
            lines=await self._field_lines(variant_id),
            price=Decimal(batch.sell_price),
            quantity=free,
            photo_file_id=await self._batch_photo(model_id, variant_id),
        )

    async def _field_lines(self, variant_id: int) -> tuple[str, ...]:
        rows = (
            await self._session.execute(
                select(CategoryAttribute.name, AttributeValue.value)
                .select_from(VariantValue)
                .join(AttributeValue, AttributeValue.id == VariantValue.value_id)
                .join(CategoryAttribute, CategoryAttribute.id == VariantValue.attribute_id)
                .where(VariantValue.variant_id == variant_id)
                .order_by(CategoryAttribute.position, VariantValue.id)
            )
        ).all()
        return tuple(
            f"{name}: {value}" for name, value in rows if not is_standard(value)
        )

    async def _batch_photo(self, model_id: int, variant_id: int) -> str | None:
        """Первое фото цвета варианта, иначе первое общее фото модели."""
        color_value_id = await self._session.scalar(
            select(VariantValue.value_id)
            .join(CategoryAttribute, CategoryAttribute.id == VariantValue.attribute_id)
            .where(
                VariantValue.variant_id == variant_id,
                CategoryAttribute.name == "Цвет",
            )
            .limit(1)
        )
        rows = (
            await self._session.execute(
                select(ModelPhoto.value_id, ModelPhoto.file_id)
                .where(ModelPhoto.model_id == model_id)
                .order_by(ModelPhoto.position, ModelPhoto.id)
            )
        ).all()
        general = None
        color = None
        for value_id, file_id in rows:
            if value_id is None and general is None:
                general = file_id
            elif color_value_id is not None and value_id == color_value_id and color is None:
                color = file_id
        return color or general
