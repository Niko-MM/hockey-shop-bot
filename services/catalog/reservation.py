"""Бронь витрины: покупатель и удержание партий.

Один путь для клюшек, формы и аксессуаров. Свободный остаток читается
заново в текущей транзакции, цена фиксируется в unit_price.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from db.shop_models import Customer, ReservationStatus, ShopBatch, ShopReservation
from services.catalog.selection import Selection
from services.catalog.stock import StockItem, StockLoader
from services.order_code import allocate


class ReservationService:
    """Держит штуки за покупателем. Сессию не коммитит: вызывающий коммитит сразу, до Telegram."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def customer_for(self, user: Any) -> Customer | None:
        """Находит покупателя по telegram_id или создаёт строку.

        Пустой user — None. У уже известного обновляются имя и ник.
        Пустое имя при создании становится «Покупатель», при обновлении старое имя остаётся.
        Новая строка сразу получает id, на неё можно ссылаться в этой же сессии.
        """
        if user is None:
            return None
        customer = await self.session.scalar(
            select(Customer).where(Customer.telegram_id == user.id)
        )
        if customer is not None:
            customer.name = user.full_name or customer.name
            customer.username = user.username
            return customer
        customer = Customer(
            telegram_id=user.id,
            name=user.full_name or "Покупатель",
            username=user.username,
        )
        self.session.add(customer)
        await self.session.flush()
        return customer

    async def reserve(
        self,
        selection: Selection,
        customer: Customer,
    ) -> list[ShopReservation]:
        """Раскладывает selection.qty по свободным партиям раздела.

        Остаток грузится через StockLoader в этой же транзакции, поэтому
        бронь waiting, уже записанная здесь, уменьшает free.
        Штук меньше, чем просит выбор — пустой список, строки не создаются.
        Хватает — по партии одна бронь waiting со своей unit_price, в порядке партий.
        После записи остаток перечитывается: remaining минус сумма waiting.
        Если по партии ушли в минус — новые строки удаляются, номер не выделяется,
        возвращается пустой список.
        Иначе все брони заказа получают один order_no из счётчика (kind shop).
        Вызывающий коммитит сразу, до Telegram.
        """
        if selection.qty <= 0:
            return []
        items = await StockLoader().load(self.session, selection.section)
        matched = [item for item in items if selection.matches(item)]
        if sum(item.free for item in matched) < selection.qty:
            return []
        created = _allocate(matched, selection.qty, customer)
        if not created:
            return []
        self.session.add_all(created)
        await self.session.flush()
        if await _overdrawn(self.session, created):
            for row in created:
                await self.session.delete(row)
            await self.session.flush()
            return []
        order_no = await allocate(self.session, "shop")
        for row in created:
            row.order_no = order_no
        return created


def _allocate(
    items: list[StockItem],
    qty: int,
    customer: Customer,
) -> list[ShopReservation]:
    """Забирает qty штук с начала списка. На каждую затронутую партию — одна бронь."""
    left = qty
    created: list[ShopReservation] = []
    for item in items:
        take = min(left, item.free)
        if take <= 0:
            continue
        created.append(
            ShopReservation(
                batch_id=item.batch_id,
                customer_id=customer.id,
                quantity=take,
                unit_price=Decimal(item.price),
                status=ReservationStatus.WAITING,
            )
        )
        left -= take
        if left <= 0:
            break
    return created


async def _overdrawn(session: AsyncSession, created: list[ShopReservation]) -> bool:
    """True, если после записи remaining минус сумма waiting по партии меньше нуля."""
    batch_ids = [row.batch_id for row in created]
    held = (
        select(
            ShopReservation.batch_id.label("batch_id"),
            func.sum(ShopReservation.quantity).label("held_qty"),
        )
        .where(
            ShopReservation.batch_id.in_(batch_ids),
            ShopReservation.status == ReservationStatus.WAITING,
        )
        .group_by(ShopReservation.batch_id)
        .subquery()
    )
    free = await session.scalars(
        select(ShopBatch.remaining_quantity - func.coalesce(held.c.held_qty, 0))
        .outerjoin(held, held.c.batch_id == ShopBatch.id)
        .where(ShopBatch.id.in_(batch_ids))
    )
    return any(int(value) < 0 for value in free)
