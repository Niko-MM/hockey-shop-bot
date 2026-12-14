"""Поиск и атомарное списание: б/у, заявка каталога, партия."""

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
    ReservationNotice,
    ReservationStatus,
    ShopBatch,
    ShopCity,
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
from repositories.orders import OrdersRepository
from repositories.writeoff import (
    WriteoffRepository,
    WriteoffResult,
    WriteoffTarget,
    parse_number,
)

pytestmark = pytest.mark.asyncio


@pytest.mark.parametrize(
    ("text", "number"),
    [
        ("#0012", 12),
        ("0012", 12),
        ("12", 12),
        ("#10000", 10000),
        ("10000", 10000),
        ("#010000", 10000),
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


async def test_find_waiting_order_past_four_digits(shop_session):
    city, _category, _brand, model, customer = await _catalog(shop_session)
    batch = await _batch(shop_session, city, model, remaining=1, signature="wide")
    shop_session.add(_reserve(batch, customer, 1, order_no=10000))
    await shop_session.flush()

    target = await WriteoffRepository(shop_session).find(10000)

    assert target is not None
    assert target.kind == "order"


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


async def test_find_batch_hides_standard_brand_and_color(shop_session):
    """Фирма и цвет «Стандарт» не попадают ни в заголовок, ни в строки."""
    city = ShopCity(name="Магазин")
    brand = Brand(name="Стандарт")
    shop_session.add_all([city, brand])
    await shop_session.flush()
    category = await shop_session.scalar(select(Category).where(Category.name == "Клюшки"))
    assert category is not None
    grip = await _attribute(shop_session, category.id, "Хват")
    color = await _attribute(shop_session, category.id, "Цвет")
    model = ProductModel(category_id=category.id, brand_id=brand.id, name="Hyperlite")
    shop_session.add(model)
    await shop_session.flush()
    batch = await _batch(shop_session, city, model, remaining=2, signature="standard")
    await _bind(shop_session, batch.variant_id, grip, "левый")
    await _bind(shop_session, batch.variant_id, color, "Стандарт")

    target = await WriteoffRepository(shop_session).find(batch.id)

    assert target == WriteoffTarget(
        kind="batch",
        key=batch.id,
        title="Клюшки · Hyperlite",
        lines=("Хват: левый",),
        price=Decimal("10000.00"),
        quantity=2,
        photo_file_id=None,
    )
    assert "Стандарт" not in target.title
    assert "Цвет: Стандарт" not in target.lines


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


async def test_find_exact_splits_order_and_batch_with_same_number(shop_session):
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
    repo = WriteoffRepository(shop_session)
    number = free_batch.id

    assert await repo.find_exact("batch", number) == WriteoffTarget(
        kind="batch",
        key=number,
        title="Клюшки · Bauer · Hyperlite",
        lines=(),
        price=Decimal("10000.00"),
        quantity=4,
        photo_file_id=None,
    )
    assert await repo.find_exact("order", number) == WriteoffTarget(
        kind="order",
        key=number,
        title="Перчатки · Bauer · Vapor",
        lines=(),
        price=Decimal("15000.00"),
        quantity=1,
        photo_file_id=None,
        order_id=reservation.id,
    )
    assert await repo.find_exact("sale", number) is None


async def test_unknown_number_is_none(shop_session):
    assert await WriteoffRepository(shop_session).find(99999) is None


def _fresh(statement):
    return statement.execution_options(populate_existing=True)


async def _status(session, model, row_id: int):
    return await session.scalar(
        _fresh(select(model.status).where(model.id == row_id))
    )


async def _remaining(session, batch_id: int) -> int:
    value = await session.scalar(
        _fresh(select(ShopBatch.remaining_quantity).where(ShopBatch.id == batch_id))
    )
    assert value is not None
    return int(value)


async def _closed_by(session, model, row_id: int):
    return await session.scalar(
        _fresh(select(model.closed_by).where(model.id == row_id))
    )


async def test_apply_available_used_writes_off_once(shop_session):
    stick = _stick("player", "left", UsedStickStatus.AVAILABLE)
    other = _stick("goalie", "right", UsedStickStatus.AVAILABLE, "CCM")
    shop_session.add_all([stick, other])
    await shop_session.flush()
    repo = WriteoffRepository(shop_session)

    result = await repo.apply("used", stick.id, closed_by=7)
    again = await repo.apply("used", stick.id, closed_by=9)

    assert result == WriteoffResult(done=True)
    assert again == WriteoffResult(done=False)
    assert await _status(shop_session, UsedStick, stick.id) == UsedStickStatus.WRITTEN_OFF
    assert await _status(shop_session, UsedStick, other.id) == UsedStickStatus.AVAILABLE


async def test_apply_reserved_used_returns_notices_and_second_call_is_false(shop_session):
    stick = _stick("player", "left", UsedStickStatus.RESERVED)
    other = _stick("goalie", "right", UsedStickStatus.RESERVED, "CCM")
    shop_session.add_all([stick, other])
    await shop_session.flush()
    order = UsedOrder(stick_id=stick.id, customer_id=None, status=UsedOrderStatus.WAITING)
    cancelled = UsedOrder(
        stick_id=stick.id,
        customer_id=None,
        status=UsedOrderStatus.CANCELLED,
    )
    other_order = UsedOrder(
        stick_id=other.id,
        customer_id=None,
        status=UsedOrderStatus.WAITING,
    )
    shop_session.add_all([cancelled, order, other_order])
    await shop_session.flush()
    shop_session.add_all(
        [
            UsedOrderNotice(
                stick_id=stick.id,
                order_id=order.id,
                chat_id=1,
                message_id=41,
                kind="text",
                body="первая",
            ),
            UsedOrderNotice(
                stick_id=stick.id,
                order_id=order.id,
                chat_id=2,
                message_id=42,
                kind="text",
                body="вторая",
            ),
        ]
    )
    await shop_session.flush()
    repo = WriteoffRepository(shop_session)

    result = await repo.apply("used", stick.id, closed_by=7)
    again = await repo.apply("used", stick.id, closed_by=9)

    assert result.done is True
    assert result.closed_at is not None
    assert result.text == ""
    assert [notice.message_id for notice in result.notices] == [41, 42]
    assert again == WriteoffResult(done=False)
    assert await _status(shop_session, UsedStick, stick.id) == UsedStickStatus.SOLD
    assert await _status(shop_session, UsedOrder, order.id) == UsedOrderStatus.SOLD
    assert await _closed_by(shop_session, UsedOrder, order.id) == 7
    assert await _status(shop_session, UsedOrder, cancelled.id) == UsedOrderStatus.CANCELLED
    assert await _status(shop_session, UsedStick, other.id) == UsedStickStatus.RESERVED
    assert await _status(shop_session, UsedOrder, other_order.id) == UsedOrderStatus.WAITING


async def test_apply_order_closes_reservation_and_returns_notices(shop_session):
    city, _category, _brand, model, customer = await _catalog(shop_session)
    batch = await _batch(shop_session, city, model, remaining=5, signature="order")
    other_batch = await _batch(shop_session, city, model, remaining=4, signature="other")
    first = _reserve(batch, customer, 2, order_no=4200)
    shop_session.add(first)
    await shop_session.flush()
    second = _reserve(batch, customer, 1, order_no=4200)
    other = _reserve(other_batch, customer, 1, order_no=4300)
    shop_session.add_all([second, other])
    await shop_session.flush()
    shop_session.add_all(
        [
            ReservationNotice(
                reservation_id=first.id,
                chat_id=1,
                message_id=11,
                with_buttons=True,
            ),
            ReservationNotice(
                reservation_id=first.id,
                chat_id=2,
                message_id=22,
                with_buttons=True,
            ),
        ]
    )
    await shop_session.flush()
    repo = WriteoffRepository(shop_session)

    result = await repo.apply("order", 4200, closed_by=7)
    again = await repo.apply("order", 4200, closed_by=9)

    assert result.done is True
    assert result.closed_at is not None
    assert [notice.message_id for notice in result.notices] == [11, 22]
    assert again == WriteoffResult(done=False)
    assert await _remaining(shop_session, batch.id) == 2
    assert await _remaining(shop_session, other_batch.id) == 4
    assert await _status(shop_session, ShopReservation, first.id) == ReservationStatus.SOLD
    assert await _status(shop_session, ShopReservation, second.id) == ReservationStatus.SOLD
    assert await _status(shop_session, ShopReservation, other.id) == ReservationStatus.WAITING
    assert await _closed_by(shop_session, ShopReservation, first.id) == 7
    assert await _closed_by(shop_session, ShopReservation, second.id) == 7


async def test_apply_batch_takes_last_free_piece_once(shop_session):
    city, _category, _brand, model, customer = await _catalog(shop_session)
    batch = await _batch(shop_session, city, model, remaining=2, signature="free")
    other = await _batch(shop_session, city, model, remaining=5, signature="other")
    waiting = _reserve(batch, customer, 1, order_no=8000)
    sold = _reserve(batch, customer, 1, status=ReservationStatus.SOLD, order_no=8001)
    foreign = _reserve(other, customer, 1, order_no=8002)
    shop_session.add_all([waiting, sold, foreign])
    await shop_session.flush()
    repo = WriteoffRepository(shop_session)

    result = await repo.apply("batch", batch.id, closed_by=7)
    again = await repo.apply("batch", batch.id, closed_by=9)

    assert result == WriteoffResult(done=True)
    assert again == WriteoffResult(done=False)
    assert await _remaining(shop_session, batch.id) == 1
    assert await _remaining(shop_session, other.id) == 5
    assert await _status(shop_session, ShopReservation, waiting.id) == ReservationStatus.WAITING
    assert await _status(shop_session, ShopReservation, sold.id) == ReservationStatus.SOLD
    assert await _status(shop_session, ShopReservation, foreign.id) == ReservationStatus.WAITING


async def test_apply_batch_fully_reserved_leaves_remaining(shop_session):
    city, _category, _brand, model, customer = await _catalog(shop_session)
    batch = await _batch(shop_session, city, model, remaining=3, signature="held")
    other = await _batch(shop_session, city, model, remaining=3, signature="free")
    held = _reserve(batch, customer, 2, order_no=8100)
    rest = _reserve(batch, customer, 1, order_no=8101)
    shop_session.add_all([held, rest])
    await shop_session.flush()
    repo = WriteoffRepository(shop_session)

    result = await repo.apply("batch", batch.id, closed_by=7)

    assert result == WriteoffResult(done=False)
    assert await _remaining(shop_session, batch.id) == 3
    assert await _remaining(shop_session, other.id) == 3
    assert await _status(shop_session, ShopReservation, held.id) == ReservationStatus.WAITING
    assert await _status(shop_session, ShopReservation, rest.id) == ReservationStatus.WAITING
