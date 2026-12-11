"""Заявки: каталожные брони и б/у в одном списке. Сессию не коммитит."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from typing import Literal

from sqlalchemy import func, select, update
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
    UsedOrderNotice,
    UsedOrderStatus,
    UsedStick,
    UsedStickStatus,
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
    closed_at: datetime | None


@dataclass(frozen=True)
class UsedClose:
    """Итог закрытия заявки б/у.

    already_closed — заявка уже не waiting, notices пуст.
    """

    already_closed: bool
    notices: list[UsedOrderNotice]
    closed_at: datetime | None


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
    """Чтение заявок и закрытие. Сессию не коммитит."""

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
        """Закрывает waiting-брони заказа с тем же order_no.

        sold списывает quantity выражением remaining_quantity - quantity.
        Пустой UPDATE — already_closed, остаток не меняется.
        """
        reservation = await self._session.get(ShopReservation, reservation_id)
        if reservation is None or reservation.order_no is None:
            return ReservationClose(already_closed=True, notices=[], closed_at=None)

        now = datetime.now(timezone.utc)
        status = ReservationStatus.SOLD if sold else ReservationStatus.CANCELLED
        updated = await self._session.execute(
            update(ShopReservation)
            .where(
                ShopReservation.order_no == reservation.order_no,
                ShopReservation.status == ReservationStatus.WAITING,
            )
            .values(status=status, closed_at=now, closed_by=closed_by)
            .returning(ShopReservation.batch_id, ShopReservation.quantity)
        )
        rows = updated.all()
        if not rows:
            return ReservationClose(already_closed=True, notices=[], closed_at=None)

        if sold:
            for batch_id, quantity in rows:
                await self._session.execute(
                    update(ShopBatch)
                    .where(ShopBatch.id == batch_id)
                    .values(
                        remaining_quantity=func.max(
                            0,
                            ShopBatch.remaining_quantity - quantity,
                        )
                    )
                )

        notices = list(
            await self._session.scalars(
                select(ReservationNotice)
                .where(ReservationNotice.reservation_id == reservation_id)
                .order_by(ReservationNotice.id)
            )
        )
        return ReservationClose(already_closed=False, notices=notices, closed_at=now)

    async def close_used(self, order_id: int, sold: bool, closed_by: int) -> UsedClose:
        """Закрывает заявку б/у, только пока она waiting и клюшка reserved."""
        order = await self._session.get(UsedOrder, order_id)
        if order is None:
            return UsedClose(already_closed=True, notices=[], closed_at=None)

        stick_status = UsedStickStatus.SOLD if sold else UsedStickStatus.AVAILABLE
        swapped = await self._session.execute(
            update(UsedStick)
            .where(
                UsedStick.id == order.stick_id,
                UsedStick.status == UsedStickStatus.RESERVED,
            )
            .values(status=stick_status)
        )
        if swapped.rowcount != 1:
            return UsedClose(already_closed=True, notices=[], closed_at=None)

        now = datetime.now(timezone.utc)
        order_status = UsedOrderStatus.SOLD if sold else UsedOrderStatus.CANCELLED
        closed = await self._session.execute(
            update(UsedOrder)
            .where(
                UsedOrder.id == order_id,
                UsedOrder.status == UsedOrderStatus.WAITING,
            )
            .values(status=order_status, closed_at=now, closed_by=closed_by)
        )
        if closed.rowcount != 1:
            return UsedClose(already_closed=True, notices=[], closed_at=None)

        notices = list(
            await self._session.scalars(
                select(UsedOrderNotice)
                .where(UsedOrderNotice.order_id == order_id)
                .order_by(UsedOrderNotice.id)
            )
        )
        return UsedClose(already_closed=False, notices=notices, closed_at=now)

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
