"""Поиск списания по номеру: б/у, заявка каталога, партия."""

from decimal import Decimal

import pytest
from sqlalchemy import select

from db.shop_models import (
    AttributeValue,
    Brand,
    Category,
    CategoryAttribute,
    Customer,
    ModelPhoto,
    ProductModel,
    ReservationStatus,
    ShopBatch,
    ShopCity,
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
from repositories.writeoff import WriteoffRepository, WriteoffTarget, parse_number

pytestmark = pytest.mark.asyncio


@pytest.mark.parametrize(
    ("text", "number"),
    [
        ("#0012", 12),
        ("0012", 12),
        ("12", 12),
        ("  #0012  ", 12),
        ("", None),
        ("   ", None),
        ("abc", None),
        ("12a", None),
        ("#", None),
        ("0", None),
        ("000", None),
        ("#0", None),
        ("-1", None),
    ],
)
async def test_parse_number(text: str, number: int | None):
    assert parse_number(text) == number


async def _catalog(session):
    city = ShopCity(name="Магазин")
    brand = Brand(name="Bauer")
    session.add_all([city, brand])
    await session.flush()
    category = await session.scalar(select(Category).where(Category.name == "Клюшки"))
    assert category is not None
    model = ProductModel(category_id=category.id, brand_id=brand.id, name="Hyperlite")
    customer = Customer(telegram_id=501, name="Иван", username="ivan")
    session.add_all([model, customer])
    await session.flush()
    return city, category, brand, model, customer


async def _batch(
    session,
    city,
    model,
    *,
    remaining: int,
    signature: str,
    price: str = "10000.00",
    quantity_in: int | None = None,
) -> ShopBatch:
    variant = Variant(model_id=model.id, signature=signature)
    session.add(variant)
    await session.flush()
    incoming = remaining if quantity_in is None else quantity_in
    batch = ShopBatch(
        variant_id=variant.id,
        city_id=city.id,
        sell_price=Decimal(price),
        quantity_in=incoming,
        remaining_quantity=remaining,
    )
    session.add(batch)
    await session.flush()
    return batch


def _reserve(
    batch,
    customer,
    quantity: int,
    *,
    status: ReservationStatus = ReservationStatus.WAITING,
    unit_price: str = "10000.00",
    order_no: int | None = None,
) -> ShopReservation:
    return ShopReservation(
        batch_id=batch.id,
        customer_id=customer.id,
        quantity=quantity,
        unit_price=Decimal(unit_price),
        status=status,
        order_no=order_no,
    )


async def _attribute(session, category_id: int, name: str) -> CategoryAttribute:
    row = await session.scalar(
        select(CategoryAttribute).where(
            CategoryAttribute.category_id == category_id,
            CategoryAttribute.name == name,
        )
    )
    assert row is not None
    return row


async def _bind(session, variant_id: int, attribute: CategoryAttribute, value: str) -> int:
    row = AttributeValue(attribute_id=attribute.id, value=value)
    session.add(row)
    await session.flush()
    session.add(
        VariantValue(
            variant_id=variant_id,
            attribute_id=attribute.id,
            value_id=row.id,
        )
    )
    await session.flush()
    return row.id


def _stick(kind: str, grip: str, status: UsedStickStatus, description: str = "Bauer") -> UsedStick:
    return UsedStick(
        kind=kind,
        grip=grip,
        price=Decimal("2500.00"),
        description=description,
        status=status,
    )


async def test_find_available_used(shop_session):
    stick = _stick("player", "left", UsedStickStatus.AVAILABLE, "Bauer\nФлекс: 77")
    shop_session.add(stick)
    await shop_session.flush()
    shop_session.add_all(
        [
            UsedPhoto(stick_id=stick.id, file_id="later", position=2),
            UsedPhoto(stick_id=stick.id, file_id="first", position=0),
            UsedPhoto(stick_id=stick.id, file_id="middle", position=1),
            UsedOrder(stick_id=stick.id, customer_id=None, status=UsedOrderStatus.CANCELLED),
        ]
    )
    await shop_session.flush()

    target = await WriteoffRepository(shop_session).find(stick.id)

    assert target == WriteoffTarget(
        kind="used",
        key=stick.id,
        title="Б/у · Полевая · Левый",
        lines=("Bauer\nФлекс: 77",),
        price=Decimal("2500.00"),
        quantity=1,
        photo_file_id="first",
        order_id=None,
    )


async def test_find_reserved_used_pulls_waiting_order(shop_session):
    stick = _stick("goalie", "right", UsedStickStatus.RESERVED, "CCM")
    shop_session.add(stick)
    await shop_session.flush()
    cancelled = UsedOrder(stick_id=stick.id, customer_id=None, status=UsedOrderStatus.CANCELLED)
    waiting = UsedOrder(stick_id=stick.id, customer_id=None, status=UsedOrderStatus.WAITING)
    shop_session.add_all([cancelled, waiting])
    await shop_session.flush()

    target = await WriteoffRepository(shop_session).find(stick.id)

    assert target == WriteoffTarget(
        kind="used",
        key=stick.id,
        title="Б/у · Вратарская · Правый",
        lines=("CCM",),
        price=Decimal("2500.00"),
        quantity=1,
        photo_file_id=None,
        order_id=waiting.id,
    )
    assert target.order_id != cancelled.id


@pytest.mark.parametrize("status", [UsedStickStatus.SOLD, UsedStickStatus.WRITTEN_OFF])
async def test_sold_or_written_off_used_is_none(shop_session, status: UsedStickStatus):
    stick = _stick("player", "left", status)
    shop_session.add(stick)
    await shop_session.flush()

    assert await WriteoffRepository(shop_session).find(stick.id) is None


async def test_find_waiting_order(shop_session):
    city, category, _brand, model, customer = await _catalog(shop_session)
    grip = await _attribute(shop_session, category.id, "Хват")
    color = await _attribute(shop_session, category.id, "Цвет")
    batch = await _batch(shop_session, city, model, remaining=5, signature="order")
    color_id = await _bind(shop_session, batch.variant_id, color, "белый")
    await _bind(shop_session, batch.variant_id, grip, "левый")
    shop_session.add_all(
        [
            ModelPhoto(model_id=model.id, value_id=color_id, file_id="later", position=1),
            ModelPhoto(model_id=model.id, value_id=color_id, file_id="first", position=0),
            ModelPhoto(model_id=model.id, value_id=None, file_id="general", position=0),
        ]
    )
    reservation = _reserve(batch, customer, 2, order_no=4200)
    shop_session.add(reservation)
    await shop_session.flush()

    target = await WriteoffRepository(shop_session).find(4200)
    view = next(
        item
        for item in await OrdersRepository(shop_session).waiting()
        if item.kind == "shop" and item.key == 4200
    )

    assert target == WriteoffTarget(
        kind="order",
        key=4200,
        title=view.title,
        lines=view.lines,
        price=view.amount,
        quantity=view.quantity,
        photo_file_id=view.photo_file_id,
        order_id=view.order_id,
    )
    assert target.title == "Клюшки · Bauer · Hyperlite · левый · белый"
    assert target.lines == ("Хват: левый", "Цвет: белый")
    assert target.price == Decimal("20000.00")
    assert target.quantity == 2
    assert target.photo_file_id == "first"
    assert target.order_id == reservation.id


async def test_find_batch_with_free_stock(shop_session):
    city, category, _brand, model, customer = await _catalog(shop_session)
    grip = await _attribute(shop_session, category.id, "Хват")
    color = await _attribute(shop_session, category.id, "Цвет")
    batch = await _batch(
        shop_session,
        city,
        model,
        remaining=5,
        signature="free",
        price="11000.00",
    )
    color_id = await _bind(shop_session, batch.variant_id, color, "белый")
    await _bind(shop_session, batch.variant_id, grip, "левый")
    shop_session.add_all(
        [
            ModelPhoto(model_id=model.id, value_id=color_id, file_id="later", position=1),
            ModelPhoto(model_id=model.id, value_id=color_id, file_id="color", position=0),
            ModelPhoto(model_id=model.id, value_id=None, file_id="general", position=0),
            _reserve(batch, customer, 2, order_no=9000),
            _reserve(batch, customer, 1, status=ReservationStatus.SOLD, order_no=9001),
        ]
    )
    await shop_session.flush()

    target = await WriteoffRepository(shop_session).find(batch.id)

    assert target == WriteoffTarget(
        kind="batch",
        key=batch.id,
        title="Клюшки · Bauer · Hyperlite",
        lines=("Хват: левый", "Цвет: белый"),
        price=Decimal("11000.00"),
        quantity=3,
        photo_file_id="color",
    )


async def test_batch_photo_falls_back_to_general(shop_session):
    city, category, _brand, model, _customer = await _catalog(shop_session)
    color = await _attribute(shop_session, category.id, "Цвет")
    batch = await _batch(shop_session, city, model, remaining=2, signature="plain")
    color_id = await _bind(shop_session, batch.variant_id, color, "белый")
    foreign = AttributeValue(attribute_id=color.id, value="чёрный")
    shop_session.add(foreign)
    await shop_session.flush()
    shop_session.add_all(
        [
            ModelPhoto(model_id=model.id, value_id=foreign.id, file_id="other-color", position=0),
            ModelPhoto(model_id=model.id, value_id=None, file_id="later", position=1),
            ModelPhoto(model_id=model.id, value_id=None, file_id="general", position=0),
        ]
    )
    await shop_session.flush()

    target = await WriteoffRepository(shop_session).find(batch.id)

    assert target is not None
    assert color_id != foreign.id
    assert target.photo_file_id == "general"
    assert target.lines == ("Цвет: белый",)


async def test_batch_without_free_stock_is_none(shop_session):
    city, _category, _brand, model, customer = await _catalog(shop_session)
    held = await _batch(shop_session, city, model, remaining=4, signature="held")
    empty = await _batch(
        shop_session,
        city,
        model,
        remaining=0,
        signature="empty",
        quantity_in=1,
    )
    shop_session.add(_reserve(held, customer, 4, order_no=held.id + 10000))
    await shop_session.flush()
    repo = WriteoffRepository(shop_session)

    assert await repo.find(held.id) is None
    assert await repo.find(empty.id) is None


async def test_waiting_order_beats_batch_with_same_number(shop_session):
    city, _sticks, brand, stick_model, customer = await _catalog(shop_session)
    gloves = await shop_session.scalar(select(Category).where(Category.name == "Перчатки"))
    assert gloves is not None
    vapor = ProductModel(category_id=gloves.id, brand_id=brand.id, name="Vapor")
    shop_session.add(vapor)
    await shop_session.flush()
    free_batch = await _batch(
        shop_session,
        city,
        stick_model,
        remaining=4,
        signature="sticks",
        price="10000.00",
    )
    order_batch = await _batch(
        shop_session,
        city,
        vapor,
        remaining=2,
        signature="gloves",
        price="15000.00",
    )
    reservation = _reserve(
        order_batch,
        customer,
        1,
        unit_price="15000.00",
        order_no=free_batch.id,
    )
    shop_session.add(reservation)
    await shop_session.flush()

    target = await WriteoffRepository(shop_session).find(free_batch.id)

    assert target == WriteoffTarget(
        kind="order",
        key=free_batch.id,
        title="Перчатки · Bauer · Vapor",
        lines=(),
        price=Decimal("15000.00"),
        quantity=1,
        photo_file_id=None,
        order_id=reservation.id,
    )


async def test_unknown_number_is_none(shop_session):
    assert await WriteoffRepository(shop_session).find(99999) is None
