"""Запись б/у клюшки: статус, цена, порядок фото и номер из order_numbers."""

from decimal import Decimal

import pytest
from sqlalchemy import select

from db.shop_models import OrderNumber, UsedPhoto, UsedStick
from repositories.used import UsedStickRepository

pytestmark = pytest.mark.asyncio


async def test_create_stores_available_stick_and_photos_in_order(shop_session):
    file_ids = ["shot-a", "shot-b", "shot-c"]
    stick = await UsedStickRepository(shop_session).create(
        kind="player",
        grip="left",
        description="Bauer",
        photos=file_ids,
        created_by=777,
        price=Decimal("2500"),
    )
    await shop_session.commit()

    saved = await shop_session.scalar(select(UsedStick).where(UsedStick.id == stick.id))
    photos = (
        await shop_session.scalars(
            select(UsedPhoto)
            .where(UsedPhoto.stick_id == stick.id)
            .order_by(UsedPhoto.position)
        )
    ).all()

    assert saved is not None
    assert saved.status == "available"
    assert saved.created_by == 777
    assert saved.price == Decimal("2500")
    assert [photo.position for photo in photos] == list(range(len(file_ids)))
    assert [photo.file_id for photo in photos] == file_ids


async def test_create_stores_zero_price_when_price_is_none(shop_session):
    stick = await UsedStickRepository(shop_session).create(
        kind="player",
        grip="right",
        description="CCM",
        photos=["shot"],
        created_by=777,
        price=None,
    )
    await shop_session.commit()

    saved = await shop_session.scalar(select(UsedStick).where(UsedStick.id == stick.id))

    assert saved is not None
    assert saved.price == Decimal("0")


async def test_create_keeps_only_ten_photos(shop_session):
    file_ids = [f"file-{index}" for index in range(12)]
    stick = await UsedStickRepository(shop_session).create(
        kind="goalie",
        grip="left",
        description="Warrior",
        photos=file_ids,
        created_by=777,
        price=Decimal("2500"),
    )
    await shop_session.commit()

    photos = (
        await shop_session.scalars(
            select(UsedPhoto)
            .where(UsedPhoto.stick_id == stick.id)
            .order_by(UsedPhoto.position)
        )
    ).all()

    assert len(photos) == 10
    assert [photo.position for photo in photos] == list(range(10))
    assert [photo.file_id for photo in photos] == file_ids[:10]


async def test_create_assigns_distinct_order_numbers(shop_session):
    repo = UsedStickRepository(shop_session)
    first = await repo.create(
        kind="player",
        grip="left",
        description="первая",
        photos=["one"],
        created_by=777,
        price=Decimal("2500"),
    )
    await shop_session.commit()
    second = await repo.create(
        kind="player",
        grip="right",
        description="вторая",
        photos=["two"],
        created_by=777,
        price=Decimal("2500"),
    )
    await shop_session.commit()

    numbers = (
        await shop_session.scalars(
            select(OrderNumber.id).where(OrderNumber.kind == "used").order_by(OrderNumber.id)
        )
    ).all()

    assert first.id != second.id
    assert numbers == [first.id, second.id]


async def test_create_rejects_empty_photos(shop_session):
    with pytest.raises(ValueError):
        await UsedStickRepository(shop_session).create(
            kind="player",
            grip="left",
            description="без фото",
            photos=[],
            created_by=777,
            price=Decimal("2500"),
        )
