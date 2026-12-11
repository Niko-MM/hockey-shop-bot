"""Сквозной номер заявки: код #0012 и следующая цифра из order_numbers."""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from db.shop_models import OrderNumber


def order_code(n: int) -> str:
    """Короткий код: 12 → #0012. Длиннее четырёх цифр не обрезается."""
    return f"#{n:04d}"


async def allocate(session: AsyncSession, kind: str) -> int:
    """Вставляет строку order_numbers и возвращает её id.

    Сессию не коммитит: номер закрепляется вместе с заявкой.
    База не выдаёт этот id повторно, даже если строку потом удалили.
    """
    row = OrderNumber(kind=kind)
    session.add(row)
    await session.flush()
    return row.id
