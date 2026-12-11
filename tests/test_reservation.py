"""Бронь витрины: покупатель, шлем из «Формы», раскладка по партиям."""

from decimal import Decimal

import pytest
from sqlalchemy import func, select, text

from db.shop_models import (
    AttributeValue,
    Brand,
    Category,
    CategoryAttribute,
    Customer,
    OrderNumber,
    ProductModel,
    ShopBatch,
    ShopCity,
    ShopReservation,
    UsedStick,
    UsedStickStatus,
    Variant,
    VariantValue,
)
from services.catalog.reservation import ReservationService
from services.catalog.selection import Selection
from services.catalog.stock import StockItem

pytestmark = pytest.mark.asyncio


class _User:
    def __init__(self, user_id: int, full_name: str, username: str | None) -> None:
        self.id = user_id
        self.full_name = full_name
        self.username = username


async def _place(session, category_name: str, section: str, brand_name: str):
    category = await session.scalar(select(Category).where(Category.name == category_name))
    assert category is not None
    category.section = section
    city = ShopCity(name="Казань")
    brand = Brand(name=brand_name)
    session.add_all([city, brand])
    await session.flush()
    return category, city, brand


async def _sell(
    session,
    category: Category,
    brand: Brand,
    city: ShopCity,
    model_name: str,
    batches: list[tuple[int, str]],
    *,
    photo: str | None = None,
    fields: list[tuple[str, str]] | None = None,
) -> tuple[ProductModel, list[ShopBatch], dict[str, tuple[int, int]]]:
    """Одна комбинация и её партии. Повторный вызов с тем же именем модели дописывает вариант."""
    model = await session.scalar(
        select(ProductModel).where(
            ProductModel.category_id == category.id,
            ProductModel.brand_id == brand.id,
            ProductModel.name == model_name,
        )
    )
    if model is None:
        model = ProductModel(
            category_id=category.id,
            brand_id=brand.id,
            name=model_name,
            photo_file_id=photo,
        )
        session.add(model)
        await session.flush()
    signature = "|".join(f"{name}={raw}" for name, raw in fields or []) or model_name
    variant = Variant(model_id=model.id, signature=signature)
    session.add(variant)
    await session.flush()
    links: dict[str, tuple[int, int]] = {}
    for name, raw in fields or []:
        attribute = await session.scalar(
            select(CategoryAttribute).where(
                CategoryAttribute.category_id == category.id,
                CategoryAttribute.name == name,
            )
        )
        assert attribute is not None
        value = AttributeValue(attribute_id=attribute.id, value=raw)
        session.add(value)
        await session.flush()
        session.add(
            VariantValue(
                variant_id=variant.id,
                attribute_id=attribute.id,
                value_id=value.id,
            )
        )
        links[name] = (attribute.id, value.id)
    created: list[ShopBatch] = []
    for remaining, price in batches:
        batch = ShopBatch(
            variant_id=variant.id,
            city_id=city.id,
            sell_price=Decimal(price),
            quantity_in=remaining,
            remaining_quantity=remaining,
        )
        session.add(batch)
        created.append(batch)
    await session.flush()
    return model, created, links


async def _stored(session) -> list[ShopReservation]:
    return list((await session.scalars(select(ShopReservation).order_by(ShopReservation.id))).all())


async def _counter_after_used(session) -> int:
    """Сдвигает счётчик на max id б/у, как после миграции. Возвращает этот max."""
    topped = await session.scalar(select(func.max(UsedStick.id)))
    assert topped is not None
    await session.execute(
        text(
            "INSERT INTO sqlite_sequence (name, seq) "
            "SELECT 'order_numbers', COALESCE((SELECT MAX(id) FROM used_sticks), 0) "
            "WHERE NOT EXISTS ("
            "SELECT 1 FROM sqlite_sequence WHERE name = 'order_numbers')"
        )
    )
    return int(topped)


async def test_customer_for_finds_or_creates(shop_session):
    """Новый telegram_id создаёт покупателя, повторный визит обновляет имя и ник."""
    service = ReservationService(shop_session)
    assert await service.customer_for(None) is None
    assert await shop_session.scalar(select(Customer).where(Customer.telegram_id == 10)) is None

    created = await service.customer_for(_User(10, "Иван", "ivan"))
    assert created is not None
    renamed = await service.customer_for(_User(10, "Иван Петров", None))
    assert renamed is not None
    assert renamed.id == created.id
    assert renamed.name == "Иван Петров"
    assert renamed.username is None

    kept = await service.customer_for(_User(10, "", "ivan"))
    assert kept is not None
    assert kept.name == "Иван Петров"
    assert kept.username == "ivan"

    guest = await service.customer_for(_User(11, "", "tape"))
    assert guest is not None
    assert guest.id != created.id
    assert guest.name == "Покупатель"
    assert guest.username == "tape"

    found = await shop_session.scalar(select(Customer).where(Customer.telegram_id == 10))
    assert found is not None
    assert found.id == created.id
    assert found.name == "Иван Петров"


async def test_gear_helmet_reservation_holds_last_piece(shop_session):
    """Бронь шлема из «Формы» пишет waiting. Вторая на последнюю штуку — пусто.

    Две штуки при остатке 1 тоже пусто и ничего не записывают.
    Размер L в эту бронь не попадает, remaining партии не списывается.
    """
    category, city, brand = await _place(shop_session, "Шлемы", "gear", "Bauer")
    model, medium, links = await _sell(
        shop_session,
        category,
        brand,
        city,
        "Re-Akt",
        [(1, "18000.00")],
        photo="AgAC_helm",
        fields=[("Размер", "M")],
    )
    _same_model, large, _large_links = await _sell(
        shop_session,
        category,
        brand,
        city,
        "Re-Akt",
        [(1, "19000.00")],
        fields=[("Размер", "L")],
    )
    service = ReservationService(shop_session)
    customer = await service.customer_for(_User(42, "Максим", "max"))
    assert customer is not None
    attr_id, value_id = links["Размер"]

    def pick(qty: int) -> Selection:
        return Selection(
            section="gear",
            category_id=category.id,
            brand_id=brand.id,
            model_id=model.id,
            picked=[(attr_id, value_id)],
            qty=qty,
        )

    assert await service.reserve(pick(2), customer) == []
    assert await _stored(shop_session) == []

    created = await service.reserve(pick(1), customer)
    assert len(created) == 1
    assert created[0].status == "waiting"
    assert created[0].batch_id == medium[0].id
    assert created[0].customer_id == customer.id
    assert created[0].quantity == 1
    assert created[0].unit_price == Decimal("18000")
    assert medium[0].remaining_quantity == 1

    assert await service.reserve(pick(1), customer) == []
    stored = await _stored(shop_session)
    assert len(stored) == 1
    assert stored[0].id == created[0].id
    assert stored[0].status == "waiting"
    assert stored[0].batch_id == medium[0].id
    assert large[0].id != medium[0].id
    assert all(row.batch_id != large[0].id for row in stored)


async def test_reserve_splits_stick_qty_across_batches(shop_session):
    """Три клюшки — две брони waiting: сначала дешёвая партия, потом следующая, со своей ценой.

    У обеих броней один order_no из счётчика. Он выше id б/у клюшки:
    счётчик уже сдвинут, как после миграции.
    """
    shop_session.add(
        UsedStick(
            kind="player",
            grip="left",
            price=Decimal("2500.00"),
            description="старая",
            status=UsedStickStatus.AVAILABLE,
        )
    )
    await shop_session.flush()
    max_used = await _counter_after_used(shop_session)
    category, city, brand = await _place(shop_session, "Клюшки", "sticks", "CCM")
    _model, batches, links = await _sell(
        shop_session,
        category,
        brand,
        city,
        "JetSpeed",
        [(1, "10000.00"), (2, "12000.00")],
        fields=[("Флекс", "70")],
    )
    service = ReservationService(shop_session)
    customer = await service.customer_for(_User(7, "Иван", None))
    assert customer is not None
    flex_id, flex_value = links["Флекс"]
    created = await service.reserve(
        Selection(
            section="sticks",
            category_id=category.id,
            brand_id=brand.id,
            model_id=_model.id,
            picked=[(flex_id, flex_value)],
            qty=3,
        ),
        customer,
    )

    assert [(row.batch_id, row.quantity, int(row.unit_price), row.status) for row in created] == [
        (batches[0].id, 1, 10000, "waiting"),
        (batches[1].id, 2, 12000, "waiting"),
    ]
    assert created[0].order_no == created[1].order_no
    assert created[0].order_no > max_used
    number = await shop_session.get(OrderNumber, created[0].order_no)
    assert number is not None
    assert number.kind == "shop"
    stored = await _stored(shop_session)
    assert [row.id for row in stored] == [row.id for row in created]
    assert [row.order_no for row in stored] == [created[0].order_no, created[0].order_no]


async def test_accessories_reservation_uses_same_path(shop_session):
    """Лента из «Аксессуаров» тоже становится бронью waiting. Сверх остатка — пусто."""
    category, city, brand = await _place(shop_session, "Аксессуары", "accessories", "Howies")
    model, batches, _links = await _sell(
        shop_session,
        category,
        brand,
        city,
        "Лента",
        [(2, "500.00")],
    )
    service = ReservationService(shop_session)
    customer = await service.customer_for(_User(8, "Олег", "oleg"))
    assert customer is not None
    selection = Selection(
        section="accessories",
        brand_id=brand.id,
        model_id=model.id,
        qty=2,
    )

    created = await service.reserve(selection, customer)
    assert len(created) == 1
    assert created[0].status == "waiting"
    assert created[0].batch_id == batches[0].id
    assert created[0].quantity == 2
    assert created[0].unit_price == Decimal("500")

    selection.qty = 1
    assert await service.reserve(selection, customer) == []
    assert len(await _stored(shop_session)) == 1


async def test_stale_stock_does_not_take_the_last_piece(shop_session, monkeypatch):
    """Устаревший остаток: снимок до чужой брони последней штуки не создаёт вторую waiting.

    Номер заказа при этом не выделяется: строк в order_numbers не прибавляется.
    """
    category, city, brand = await _place(shop_session, "Шлемы", "gear", "Bauer")
    model, batches, links = await _sell(
        shop_session,
        category,
        brand,
        city,
        "Re-Akt",
        [(1, "18000.00")],
        fields=[("Размер", "M")],
    )
    holder = Customer(telegram_id=1, name="Чужой", username=None)
    shop_session.add(holder)
    await shop_session.flush()
    shop_session.add(
        ShopReservation(
            batch_id=batches[0].id,
            customer_id=holder.id,
            quantity=1,
            unit_price=Decimal("18000"),
            status="waiting",
        )
    )
    await shop_session.flush()
    attr_id, value_id = links["Размер"]
    snapshot = StockItem(
        batch_id=batches[0].id,
        category_id=category.id,
        category_name=category.name,
        brand_id=brand.id,
        brand_name=brand.name,
        model_id=model.id,
        model_name=model.name,
        photo_file_id=None,
        values={attr_id: (value_id, "Размер", "M")},
        free=1,
        price=18000,
    )

    async def _load(self, session, section):
        return [snapshot]

    monkeypatch.setattr("services.catalog.reservation.StockLoader.load", _load)
    service = ReservationService(shop_session)
    customer = await service.customer_for(_User(42, "Максим", "max"))
    assert customer is not None
    numbers_before = len(list((await shop_session.scalars(select(OrderNumber))).all()))
    created = await service.reserve(
        Selection(
            section="gear",
            category_id=category.id,
            brand_id=brand.id,
            model_id=model.id,
            picked=[(attr_id, value_id)],
            qty=1,
        ),
        customer,
    )
    assert created == []
    numbers_after = len(list((await shop_session.scalars(select(OrderNumber))).all()))
    assert numbers_after == numbers_before
    stored = await _stored(shop_session)
    assert len(stored) == 1
    assert stored[0].status == "waiting"
    assert stored[0].customer_id == holder.id
