"""Заявки: каталожные брони и б/у в одном списке. Сессию не коммитит."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from typing import Literal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from db.shop_models import (
    AttributeValue,
    Brand,
    CategoryAttribute,
    Customer,
    ProductModel,
    ReservationNotice,
    ReservationStatus,
    ShopBatch,
    ShopReservation,
    UsedOrder,
    UsedOrderStatus,
    UsedStick,
    Variant,
    VariantValue,
)

_USED_KIND = {"player": "Полевая", "goalie": "Вратарская"}
_USED_GRIP = {"left": "Левый", "right": "Правый"}


@dataclass(frozen=True)
class OrderView:
    """Активная заявка в общем списке."""

    kind: Literal["shop", "used"]
    order_id: int
    customer_label: str
    title: str
    amount: Decimal
    created_at: datetime


@dataclass(frozen=True)
class ReservationClose:
    """Итог закрытия каталожной брони.

    already_closed — бронь уже не в waiting, остаток не менялся, notices пуст.
    Иначе notices — карточки этой брони: их надо обновить у админов.
    """

    already_closed: bool
    notices: list[ReservationNotice]


def _utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _customer_label(customer: Customer | None) -> str:
    if customer is None:
        return "неизвестен"
    username = (customer.username or "").lstrip("@").strip()
    if not username:
        return customer.name
    return f"{customer.name} (@{username})"


def _used_title(stick: UsedStick) -> str:
    kind = _USED_KIND.get(stick.kind, stick.kind)
    grip = _USED_GRIP.get(stick.grip, stick.grip)
    return f"Клюшка {stick.id:04d} · {kind} · {grip}"


class OrdersRepository:
    """Чтение заявок и закрытие каталожной брони. Сессию не коммитит."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def waiting(self) -> list[OrderView]:
        """Каталог и б/у со статусом waiting, старые сверху."""
        views = [*await self._shop_waiting(), *await self._used_waiting()]
        views.sort(key=lambda item: (item.created_at, item.kind, item.order_id))
        return views

    async def close_reservation(
        self,
        reservation_id: int,
        sold: bool,
        closed_by: int,
    ) -> ReservationClose:
        """Закрывает бронь и все waiting с тем же admin_message_id.

        sold списывает quantity с remaining_quantity партии.
        Повторный вызов возвращает already_closed и остаток не трогает.
        closed_by — telegram id админа. В reservations такой колонки нет,
        поэтому номер в строку брони не пишется.
        """
        reservation = await self._session.get(ShopReservation, reservation_id)
        if reservation is None or reservation.status != ReservationStatus.WAITING:
            return ReservationClose(already_closed=True, notices=[])

        now = datetime.now(timezone.utc)
        for item in await self._reservation_group(reservation):
            if item.status != ReservationStatus.WAITING:
                continue
            if sold:
                batch = await self._session.get(ShopBatch, item.batch_id)
                if batch is not None:
                    batch.remaining_quantity = max(0, batch.remaining_quantity - item.quantity)
                item.status = ReservationStatus.SOLD
            else:
                item.status = ReservationStatus.CANCELLED
            item.closed_at = now

        await self._session.flush()
        notices = list(
            await self._session.scalars(
                select(ReservationNotice)
                .where(ReservationNotice.reservation_id == reservation_id)
                .order_by(ReservationNotice.id)
            )
        )
        return ReservationClose(already_closed=False, notices=notices)

    async def _reservation_group(self, reservation: ShopReservation) -> list[ShopReservation]:
        """Одна карточка админа закрывает все брони, которые на неё ссылаются."""
        if reservation.admin_message_id is None:
            return [reservation]
        group = list(
            await self._session.scalars(
                select(ShopReservation).where(
                    ShopReservation.admin_message_id == reservation.admin_message_id,
                    ShopReservation.status == ReservationStatus.WAITING,
                )
            )
        )
        if reservation not in group:
            group.append(reservation)
        return group

    async def _shop_waiting(self) -> list[OrderView]:
        rows = (
            await self._session.execute(
                select(ShopReservation, Customer, Brand.name, ProductModel.name, Variant.id)
                .join(Customer, Customer.id == ShopReservation.customer_id)
                .join(ShopBatch, ShopBatch.id == ShopReservation.batch_id)
                .join(Variant, Variant.id == ShopBatch.variant_id)
                .join(ProductModel, ProductModel.id == Variant.model_id)
                .join(Brand, Brand.id == ProductModel.brand_id)
                .where(ShopReservation.status == ReservationStatus.WAITING)
            )
        ).all()
        lines = await self._attribute_lines({variant_id for _, _, _, _, variant_id in rows})
        views: list[OrderView] = []
        for reservation, customer, brand, model, variant_id in rows:
            views.append(
                OrderView(
                    kind="shop",
                    order_id=reservation.id,
                    customer_label=_customer_label(customer),
                    title=" · ".join([f"{brand} · {model}", *lines.get(variant_id, [])]),
                    amount=Decimal(reservation.unit_price) * reservation.quantity,
                    created_at=_utc(reservation.created_at),
                )
            )
        return views

    async def _used_waiting(self) -> list[OrderView]:
        rows = (
            await self._session.execute(
                select(UsedOrder, UsedStick, Customer)
                .join(UsedStick, UsedStick.id == UsedOrder.stick_id)
                .outerjoin(Customer, Customer.id == UsedOrder.customer_id)
                .where(UsedOrder.status == UsedOrderStatus.WAITING)
            )
        ).all()
        return [
            OrderView(
                kind="used",
                order_id=order.id,
                customer_label=_customer_label(customer),
                title=_used_title(stick),
                amount=Decimal(stick.price),
                created_at=_utc(order.created_at),
            )
            for order, stick, customer in rows
        ]

    async def _attribute_lines(self, variant_ids: set[int]) -> dict[int, list[str]]:
        if not variant_ids:
            return {}
        rows = (
            await self._session.execute(
                select(VariantValue.variant_id, CategoryAttribute.name, AttributeValue.value)
                .join(AttributeValue, AttributeValue.id == VariantValue.value_id)
                .join(CategoryAttribute, CategoryAttribute.id == VariantValue.attribute_id)
                .where(VariantValue.variant_id.in_(variant_ids))
                .order_by(CategoryAttribute.position, VariantValue.id)
            )
        ).all()
        grouped: dict[int, list[str]] = {}
        for variant_id, name, value in rows:
            grouped.setdefault(variant_id, []).append(f"{name}: {value}")
        return grouped
