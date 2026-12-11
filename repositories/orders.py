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
    Category,
    CategoryAttribute,
    Customer,
    ModelPhoto,
    ProductModel,
    ReservationNotice,
    ReservationStatus,
    ShopBatch,
    ShopReservation,
    UsedOrder,
    UsedOrderNotice,
    UsedOrderStatus,
    UsedPhoto,
    UsedStick,
    UsedStickStatus,
    Variant,
    VariantValue,
)

_USED_KIND = {"player": "Полевая", "goalie": "Вратарская"}
_USED_GRIP = {"left": "Левый", "right": "Правый"}
_HIDDEN_VALUES = frozenset({"стандарт", "standard"})


@dataclass(frozen=True)
class OrderView:
    """Активная заявка в общем списке."""

    kind: Literal["shop", "used"]
    order_id: int
    key: int
    customer_label: str
    customer_username: str | None
    title: str
    lines: tuple[str, ...]
    quantity: int
    amount: Decimal
    photo_file_id: str | None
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


def _customer_username(customer: Customer | None) -> str | None:
    if customer is None:
        return None
    username = (customer.username or "").lstrip("@").strip()
    return username or None


def _customer_label(customer: Customer | None) -> str:
    if customer is None:
        return "неизвестен"
    username = _customer_username(customer)
    if not username:
        return customer.name
    return f"{customer.name} (@{username})"


def _order_key(reservation: ShopReservation) -> int:
    if reservation.order_no is not None:
        return reservation.order_no
    return reservation.id


def _is_hidden_value(value: str) -> bool:
    text = value.strip()
    return not text or text.casefold() in _HIDDEN_VALUES


def _shop_title(category: str, brand: str, model: str, values: list[str]) -> str:
    """«Категория · Фирма · Модель · значения». Модель и значения «Стандарт» не попадают в заголовок."""
    parts = [category.strip(), brand]
    if not _is_hidden_value(model):
        parts.append(model.strip())
    parts.extend(value.strip() for value in values if not _is_hidden_value(value))
    return " · ".join(parts)


def _used_title(stick: UsedStick) -> str:
    kind = _USED_KIND.get(stick.kind, stick.kind)
    grip = _USED_GRIP.get(stick.grip, stick.grip)
    return f"Б/у · {kind} · {grip}"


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
                select(
                    ShopReservation,
                    Customer,
                    Category.name,
                    Brand.name,
                    ProductModel.name,
                    ProductModel.id,
                    Variant.id,
                )
                .join(Customer, Customer.id == ShopReservation.customer_id)
                .join(ShopBatch, ShopBatch.id == ShopReservation.batch_id)
                .join(Variant, Variant.id == ShopBatch.variant_id)
                .join(ProductModel, ProductModel.id == Variant.model_id)
                .join(Category, Category.id == ProductModel.category_id)
                .join(Brand, Brand.id == ProductModel.brand_id)
                .where(ShopReservation.status == ReservationStatus.WAITING)
            )
        ).all()
        variant_ids = {variant_id for *_, variant_id in rows}
        lines = await self._attribute_lines(variant_ids)
        color_values = await self._color_value_ids(variant_ids)
        color_photos = await self._color_photos(
            {model_id for *_, model_id, _variant_id in rows},
            {
                (model_id, color_values[variant_id])
                for *_, model_id, variant_id in rows
                if variant_id in color_values
            },
        )
        grouped: dict[int, list] = {}
        for row in rows:
            grouped.setdefault(_order_key(row[0]), []).append(row)

        views: list[OrderView] = []
        for key, group in grouped.items():
            group.sort(key=lambda item: item[0].id)
            reservation, customer, category, brand, model, model_id, variant_id = group[0]
            attrs = lines.get(variant_id, [])
            attr_lines = tuple(f"{name}: {value}" for name, value in attrs)
            value_id = color_values.get(variant_id)
            photo = color_photos.get((model_id, value_id)) if value_id is not None else None
            views.append(
                OrderView(
                    kind="shop",
                    order_id=reservation.id,
                    key=key,
                    customer_label=_customer_label(customer),
                    customer_username=_customer_username(customer),
                    title=_shop_title(category, brand, model, [value for _, value in attrs]),
                    lines=attr_lines,
                    quantity=sum(item[0].quantity for item in group),
                    amount=sum(
                        (Decimal(item[0].unit_price) * item[0].quantity for item in group),
                        Decimal(0),
                    ),
                    photo_file_id=photo or color_photos.get((model_id, None)),
                    created_at=min(_utc(item[0].created_at) for item in group),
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
        photos = await self._first_stick_photos({stick.id for _, stick, _ in rows})
        return [
            OrderView(
                kind="used",
                order_id=order.id,
                key=stick.id,
                customer_label=_customer_label(customer),
                customer_username=_customer_username(customer),
                title=_used_title(stick),
                lines=(),
                quantity=1,
                amount=Decimal(stick.price),
                photo_file_id=photos.get(stick.id),
                created_at=_utc(order.created_at),
            )
            for order, stick, customer in rows
        ]

    async def _attribute_lines(self, variant_ids: set[int]) -> dict[int, list[tuple[str, str]]]:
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
        grouped: dict[int, list[tuple[str, str]]] = {}
        for variant_id, name, value in rows:
            grouped.setdefault(variant_id, []).append((name, value))
        return grouped

    async def _color_value_ids(self, variant_ids: set[int]) -> dict[int, int]:
        if not variant_ids:
            return {}
        rows = (
            await self._session.execute(
                select(VariantValue.variant_id, VariantValue.value_id)
                .join(CategoryAttribute, CategoryAttribute.id == VariantValue.attribute_id)
                .where(
                    VariantValue.variant_id.in_(variant_ids),
                    CategoryAttribute.name == "Цвет",
                )
            )
        ).all()
        return {variant_id: value_id for variant_id, value_id in rows}

    async def _color_photos(
        self,
        model_ids: set[int],
        pairs: set[tuple[int, int]],
    ) -> dict[tuple[int, int | None], str]:
        """Первый file_id по (position, id): фото цвета пары и общее (value_id IS NULL)."""
        if not model_ids:
            return {}
        rows = (
            await self._session.execute(
                select(ModelPhoto.model_id, ModelPhoto.value_id, ModelPhoto.file_id)
                .where(ModelPhoto.model_id.in_(model_ids))
                .order_by(ModelPhoto.position, ModelPhoto.id)
            )
        ).all()
        photos: dict[tuple[int, int | None], str] = {}
        for model_id, value_id, file_id in rows:
            if value_id is not None and (model_id, value_id) not in pairs:
                continue
            photos.setdefault((model_id, value_id), file_id)
        return photos

    async def _first_stick_photos(self, stick_ids: set[int]) -> dict[int, str]:
        if not stick_ids:
            return {}
        rows = (
            await self._session.execute(
                select(UsedPhoto.stick_id, UsedPhoto.file_id)
                .where(UsedPhoto.stick_id.in_(stick_ids))
                .order_by(UsedPhoto.position, UsedPhoto.id)
            )
        ).all()
        photos: dict[int, str] = {}
        for stick_id, file_id in rows:
            photos.setdefault(stick_id, file_id)
        return photos
