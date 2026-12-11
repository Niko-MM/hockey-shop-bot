"""Номер заявки: формат #0012 и выдача без повтора удалённого id."""

import pytest
from sqlalchemy import select

from db.shop_models import OrderNumber
from services.order_code import allocate, order_code


def test_order_code_pads_short_and_keeps_long():
    assert order_code(12) == "#0012"
    assert order_code(12345) == "#12345"


@pytest.mark.asyncio
async def test_allocate_returns_distinct_ids(shop_session):
    first = await allocate(shop_session, "shop")
    second = await allocate(shop_session, "used")
    assert first != second
    rows = (await shop_session.scalars(select(OrderNumber).order_by(OrderNumber.id))).all()
    assert [row.id for row in rows] == [first, second]
    assert [row.kind for row in rows] == ["shop", "used"]


@pytest.mark.asyncio
async def test_allocate_does_not_reuse_deleted_id(shop_session):
    await allocate(shop_session, "shop")
    deleted = await allocate(shop_session, "used")
    last = await shop_session.get(OrderNumber, deleted)
    assert last is not None
    await shop_session.delete(last)
    await shop_session.flush()
    fresh = await allocate(shop_session, "shop")
    assert fresh != deleted
    assert fresh > deleted


@pytest.mark.asyncio
async def test_allocate_flushes_without_commit(shop_session):
    number = await allocate(shop_session, "shop")
    assert await shop_session.get(OrderNumber, number) is not None
    await shop_session.rollback()
    assert await shop_session.get(OrderNumber, number) is None
