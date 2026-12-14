from datetime import datetime, timezone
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

pytestmark = pytest.mark.asyncio

OLDER = datetime(2026, 3, 1, 9, 0, tzinfo=timezone.utc)
NEWER = datetime(2026, 6, 1, 9, 0, tzinfo=timezone.utc)
OLDEST = datetime(2026, 1, 1, 9, 0, tzinfo=timezone.utc)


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
    return city, category, model, customer


async def _batch(session, city, model, *, remaining: int, signature: str) -> ShopBatch:
    variant = Variant(model_id=model.id, signature=signature)
    session.add(variant)
    await session.flush()
    batch = ShopBatch(
        variant_id=variant.id,
        city_id=city.id,
        sell_price=Decimal("10000.00"),
        quantity_in=remaining,
        remaining_quantity=remaining,
    )
    session.add(batch)
    await session.flush()
    return batch


def _reserve(
    batch,
    customer,
    quantity: int,
    message_id: int | None,
    *,
    status: ReservationStatus = ReservationStatus.WAITING,
    created_at: datetime | None = None,
) -> ShopReservation:
    row = ShopReservation(
        batch_id=batch.id,
        customer_id=customer.id,
        quantity=quantity,
        unit_price=Decimal("10000.00"),
        status=status,
        admin_message_id=message_id,
    )
    if created_at is not None:
        row.created_at = created_at
    return row


async def _remaining(session, batch_id: int) -> int:
    value = await session.scalar(
        select(ShopBatch.remaining_quantity).where(ShopBatch.id == batch_id)
    )
    assert value is not None
    return value


async def _status(session, reservation_id: int):
    return await session.scalar(
        select(ShopReservation.status).where(ShopReservation.id == reservation_id)
    )


async def test_sale_decreases_batch_remaining(shop_session):
    city, _category, model, customer = await _catalog(shop_session)
    first_batch = await _batch(shop_session, city, model, remaining=5, signature="a")
    second_batch = await _batch(shop_session, city, model, remaining=4, signature="b")
    other_batch = await _batch(shop_session, city, model, remaining=7, signature="c")
    first = _reserve(first_batch, customer, 2, 100)
    second = _reserve(second_batch, customer, 1, 100)
    other = _reserve(other_batch, customer, 1, 200)
    shop_session.add_all([first, second, other])
    await shop_session.flush()
    first.order_no = second.order_no = first.id
    other.order_no = other.id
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

    result = await OrdersRepository(shop_session).close_reservation(
        first.id,
        sold=True,
        closed_by=7,
    )

    assert result.already_closed is False
    assert result.closed_at is not None
    assert [notice.message_id for notice in result.notices] == [11, 22]
    assert await _remaining(shop_session, first_batch.id) == 3
    assert await _remaining(shop_session, second_batch.id) == 3
    assert await _remaining(shop_session, other_batch.id) == 7
    assert await _status(shop_session, first.id) == ReservationStatus.SOLD
    assert await _status(shop_session, second.id) == ReservationStatus.SOLD
    assert await _status(shop_session, other.id) == ReservationStatus.WAITING


async def test_cancel_does_not_change_remaining(shop_session):
    city, _category, model, customer = await _catalog(shop_session)
    batch = await _batch(shop_session, city, model, remaining=8, signature="a")
    other_batch = await _batch(shop_session, city, model, remaining=6, signature="b")
    reservation = _reserve(batch, customer, 3, None)
    other = _reserve(other_batch, customer, 1, None)
    shop_session.add_all([reservation, other])
    await shop_session.flush()
    reservation.order_no = reservation.id
    other.order_no = other.id
    shop_session.add(
        ReservationNotice(
            reservation_id=reservation.id,
            chat_id=1,
            message_id=31,
            with_buttons=True,
        )
    )
    await shop_session.flush()

    result = await OrdersRepository(shop_session).close_reservation(
        reservation.id,
        sold=False,
        closed_by=7,
    )

    assert result.already_closed is False
    assert result.closed_at is not None
    assert [notice.message_id for notice in result.notices] == [31]
    assert await _remaining(shop_session, batch.id) == 8
    assert await _remaining(shop_session, other_batch.id) == 6
    assert await _status(shop_session, reservation.id) == ReservationStatus.CANCELLED
    assert await _status(shop_session, other.id) == ReservationStatus.WAITING


async def test_close_again_reports_already_closed(shop_session):
    city, _category, model, customer = await _catalog(shop_session)
    batch = await _batch(shop_session, city, model, remaining=5, signature="a")
    reservation = _reserve(batch, customer, 2, 100)
    shop_session.add(reservation)
    await shop_session.flush()
    reservation.order_no = reservation.id
    await shop_session.flush()
    repo = OrdersRepository(shop_session)

    first = await repo.close_reservation(reservation.id, sold=True, closed_by=7)
    again = await repo.close_reservation(reservation.id, sold=False, closed_by=9)

    assert first.already_closed is False
    assert first.closed_at is not None
    assert again.already_closed is True
    assert again.closed_at is None
    assert again.notices == []
    assert await _remaining(shop_session, batch.id) == 3
    assert await _status(shop_session, reservation.id) == ReservationStatus.SOLD


async def test_same_message_other_order_is_untouched(shop_session):
    city, _category, model, customer = await _catalog(shop_session)
    batch = await _batch(shop_session, city, model, remaining=5, signature="a")
    other_batch = await _batch(shop_session, city, model, remaining=4, signature="b")
    mine = _reserve(batch, customer, 2, 100)
    foreign = _reserve(other_batch, customer, 1, 100)
    shop_session.add_all([mine, foreign])
    await shop_session.flush()
    mine.order_no = mine.id
    foreign.order_no = foreign.id
    await shop_session.flush()

    result = await OrdersRepository(shop_session).close_reservation(
        mine.id,
        sold=True,
        closed_by=7,
    )

    assert result.already_closed is False
    assert await _status(shop_session, mine.id) == ReservationStatus.SOLD
    assert await _status(shop_session, foreign.id) == ReservationStatus.WAITING
    assert await _remaining(shop_session, batch.id) == 3
    assert await _remaining(shop_session, other_batch.id) == 4


async def test_close_used_twice_reports_already_closed(shop_session):
    stick = UsedStick(
        kind="player",
        grip="left",
        price=Decimal("2500.00"),
        description="Bauer",
        status=UsedStickStatus.RESERVED,
    )
    shop_session.add(stick)
    await shop_session.flush()
    order = UsedOrder(
        stick_id=stick.id,
        customer_id=None,
        status=UsedOrderStatus.WAITING,
    )
    shop_session.add(order)
    await shop_session.flush()
    shop_session.add(
        UsedOrderNotice(
            stick_id=stick.id,
            order_id=order.id,
            chat_id=1,
            message_id=41,
            kind="text",
            body="заявка",
        )
    )
    await shop_session.flush()
    repo = OrdersRepository(shop_session)

    first = await repo.close_used(order.id, sold=True, closed_by=7)
    again = await repo.close_used(order.id, sold=False, closed_by=9)

    assert first.already_closed is False
    assert first.closed_at is not None
    assert [notice.message_id for notice in first.notices] == [41]
    assert again.already_closed is True
    assert again.closed_at is None
    assert again.notices == []
    assert await shop_session.scalar(
        select(UsedStick.status).where(UsedStick.id == stick.id)
    ) == UsedStickStatus.SOLD
    assert await shop_session.scalar(
        select(UsedOrder.status).where(UsedOrder.id == order.id)
    ) == UsedOrderStatus.SOLD
    assert await shop_session.scalar(
        select(UsedOrder.closed_by).where(UsedOrder.id == order.id)
    ) == 7


async def test_waiting_merges_shop_and_used_oldest_first(shop_session):
    city, category, model, customer = await _catalog(shop_session)
    batch = await _batch(shop_session, city, model, remaining=5, signature="a")
    flex = await shop_session.scalar(
        select(CategoryAttribute).where(
            CategoryAttribute.category_id == category.id,
            CategoryAttribute.name == "Флекс",
        )
    )
    assert flex is not None
    flex_value = AttributeValue(attribute_id=flex.id, value="70")
    shop_session.add(flex_value)
    await shop_session.flush()
    shop_session.add(
        VariantValue(
            variant_id=batch.variant_id,
            attribute_id=flex.id,
            value_id=flex_value.id,
        )
    )
    waiting_shop = _reserve(batch, customer, 2, 100, created_at=NEWER)
    sold_shop = _reserve(
        batch,
        customer,
        1,
        100,
        status=ReservationStatus.SOLD,
        created_at=OLDEST,
    )
    shop_session.add_all([waiting_shop, sold_shop])
    stick = UsedStick(
        id=16,
        kind="player",
        grip="left",
        price=Decimal("2500.00"),
        description="Bauer",
        status=UsedStickStatus.RESERVED,
    )
    shop_session.add(stick)
    await shop_session.flush()
    waiting_used = UsedOrder(
        stick_id=stick.id,
        customer_id=None,
        status=UsedOrderStatus.WAITING,
        created_at=OLDER,
    )
    cancelled_used = UsedOrder(
        stick_id=stick.id,
        customer_id=None,
        status=UsedOrderStatus.CANCELLED,
        created_at=OLDEST,
    )
    shop_session.add_all([waiting_used, cancelled_used])
    await shop_session.flush()

    views = await OrdersRepository(shop_session).waiting()

    assert [(view.kind, view.order_id) for view in views] == [
        ("used", waiting_used.id),
        ("shop", waiting_shop.id),
    ]
    assert views[0].created_at < views[1].created_at
    assert views[0].customer_label == "неизвестен"
    assert views[0].title == "Б/у · Полевая · Левый"
    assert views[0].amount == Decimal("2500.00")
    assert views[1].customer_label == "Иван (@ivan)"
    assert views[1].title == "Клюшки · Bauer · Hyperlite · 70"
    assert views[1].amount == Decimal("20000.00")
    assert views[0].photo_file_id is None
    assert views[0].key == stick.id
    assert views[0].order_id == waiting_used.id
    assert views[0].key != views[0].order_id
    assert views[0].quantity == 1
    assert views[1].lines == ("Флекс: 70",)
    assert views[1].quantity == 2
    assert views[1].key == waiting_shop.id
    assert views[1].customer_username == "ivan"


async def test_shop_order_sums_two_batches(shop_session):
    city, _category, model, customer = await _catalog(shop_session)
    first_batch = await _batch(shop_session, city, model, remaining=5, signature="a")
    second_batch = await _batch(shop_session, city, model, remaining=4, signature="b")
    other_batch = await _batch(shop_session, city, model, remaining=3, signature="c")
    first = _reserve(first_batch, customer, 2, 100)
    second = _reserve(second_batch, customer, 1, 100)
    other = _reserve(other_batch, customer, 1, 200)
    shop_session.add_all([first, second, other])
    await shop_session.flush()
    first.order_no = second.order_no = first.id
    other.order_no = other.id
    await shop_session.flush()

    views = [
        view
        for view in await OrdersRepository(shop_session).waiting()
        if view.kind == "shop"
    ]

    assert len(views) == 2
    grouped = next(view for view in views if view.key == first.id)
    assert grouped.order_id == first.id
    assert grouped.quantity == 3
    assert grouped.amount == Decimal("30000.00")
    alone = next(view for view in views if view.key == other.id)
    assert alone.quantity == 1
    assert alone.amount == Decimal("10000.00")


async def test_shop_photo_takes_first_color_photo_by_position(shop_session):
    city, category, model, customer = await _catalog(shop_session)
    grip = await shop_session.scalar(
        select(CategoryAttribute).where(
            CategoryAttribute.category_id == category.id,
            CategoryAttribute.name == "Хват",
        )
    )
    color = await shop_session.scalar(
        select(CategoryAttribute).where(
            CategoryAttribute.category_id == category.id,
            CategoryAttribute.name == "Цвет",
        )
    )
    assert grip is not None and color is not None
    color_value = AttributeValue(attribute_id=color.id, value="белый")
    grip_value = AttributeValue(attribute_id=grip.id, value="левый")
    shop_session.add_all([color_value, grip_value])
    await shop_session.flush()
    batch = await _batch(shop_session, city, model, remaining=2, signature="color")
    shop_session.add_all(
        [
            VariantValue(
                variant_id=batch.variant_id,
                attribute_id=color.id,
                value_id=color_value.id,
            ),
            VariantValue(
                variant_id=batch.variant_id,
                attribute_id=grip.id,
                value_id=grip_value.id,
            ),
            ModelPhoto(
                model_id=model.id,
                value_id=color_value.id,
                file_id="second",
                position=1,
            ),
            ModelPhoto(
                model_id=model.id,
                value_id=color_value.id,
                file_id="first",
                position=0,
            ),
            ModelPhoto(model_id=model.id, value_id=None, file_id="general", position=0),
        ]
    )
    reservation = _reserve(batch, customer, 1, 10)
    shop_session.add(reservation)
    await shop_session.flush()
    reservation.order_no = reservation.id
    await shop_session.flush()

    view = (await OrdersRepository(shop_session).waiting())[0]

    assert view.photo_file_id == "first"
    assert view.lines == ("Хват: левый", "Цвет: белый")
    assert view.key == reservation.id


async def test_shop_photo_falls_back_to_model(shop_session):
    city, category, model, customer = await _catalog(shop_session)
    color = await shop_session.scalar(
        select(CategoryAttribute).where(
            CategoryAttribute.category_id == category.id,
            CategoryAttribute.name == "Цвет",
        )
    )
    assert color is not None
    color_value = AttributeValue(attribute_id=color.id, value="белый")
    shop_session.add(color_value)
    await shop_session.flush()
    batch = await _batch(shop_session, city, model, remaining=2, signature="plain")
    shop_session.add_all(
        [
            VariantValue(
                variant_id=batch.variant_id,
                attribute_id=color.id,
                value_id=color_value.id,
            ),
            ModelPhoto(model_id=model.id, value_id=None, file_id="later", position=1),
            ModelPhoto(model_id=model.id, value_id=None, file_id="model-file", position=0),
        ]
    )
    reservation = _reserve(batch, customer, 1, 11)
    shop_session.add(reservation)
    await shop_session.flush()
    reservation.order_no = reservation.id
    await shop_session.flush()

    view = (await OrdersRepository(shop_session).waiting())[0]

    assert view.photo_file_id == "model-file"
    assert view.lines == ("Цвет: белый",)


async def test_shop_photo_is_none_without_model_photos(shop_session):
    city, category, model, customer = await _catalog(shop_session)
    color = await shop_session.scalar(
        select(CategoryAttribute).where(
            CategoryAttribute.category_id == category.id,
            CategoryAttribute.name == "Цвет",
        )
    )
    assert color is not None
    color_value = AttributeValue(attribute_id=color.id, value="белый")
    shop_session.add(color_value)
    await shop_session.flush()
    batch = await _batch(shop_session, city, model, remaining=2, signature="bare")
    shop_session.add(
        VariantValue(
            variant_id=batch.variant_id,
            attribute_id=color.id,
            value_id=color_value.id,
        )
    )
    reservation = _reserve(batch, customer, 1, 12)
    shop_session.add(reservation)
    await shop_session.flush()
    reservation.order_no = reservation.id
    await shop_session.flush()

    view = (await OrdersRepository(shop_session).waiting())[0]

    assert view.photo_file_id is None


async def test_used_without_photo_is_none(shop_session):
    stick = UsedStick(
        id=9,
        kind="goalie",
        grip="right",
        price=Decimal("1800.00"),
        description="CCM",
        status=UsedStickStatus.RESERVED,
    )
    shop_session.add(stick)
    await shop_session.flush()
    order = UsedOrder(stick_id=stick.id, customer_id=None, status=UsedOrderStatus.WAITING)
    shop_session.add(order)
    await shop_session.flush()

    view = (await OrdersRepository(shop_session).waiting())[0]

    assert view.kind == "used"
    assert view.key == stick.id
    assert view.order_id == order.id
    assert view.title == "Б/у · Вратарская · Правый"
    assert view.photo_file_id is None
    assert view.lines == ()
    assert view.quantity == 1
    assert view.customer_username is None


async def test_used_photo_is_first_by_position(shop_session):
    stick = UsedStick(
        kind="player",
        grip="left",
        price=Decimal("2100.00"),
        description="Bauer",
        status=UsedStickStatus.RESERVED,
    )
    shop_session.add(stick)
    await shop_session.flush()
    shop_session.add_all(
        [
            UsedPhoto(stick_id=stick.id, file_id="later", position=2),
            UsedPhoto(stick_id=stick.id, file_id="first", position=0),
            UsedPhoto(stick_id=stick.id, file_id="middle", position=1),
        ]
    )
    order = UsedOrder(stick_id=stick.id, customer_id=None, status=UsedOrderStatus.WAITING)
    shop_session.add(order)
    await shop_session.flush()

    view = (await OrdersRepository(shop_session).waiting())[0]

    assert view.photo_file_id == "first"


async def _attribute(session, category_id: int, name: str):
    row = await session.scalar(
        select(CategoryAttribute).where(
            CategoryAttribute.category_id == category_id,
            CategoryAttribute.name == name,
        )
    )
    assert row is not None
    return row


async def _bind(session, variant_id: int, attribute: CategoryAttribute, value: str) -> None:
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


async def test_shop_title_is_brand_model_and_values(shop_session):
    city = ShopCity(name="Магазин")
    brand = Brand(name="Bauer")
    shop_session.add_all([city, brand])
    await shop_session.flush()
    category = await shop_session.scalar(select(Category).where(Category.name == "Перчатки"))
    assert category is not None
    size = await _attribute(shop_session, category.id, "Размер")
    color = await _attribute(shop_session, category.id, "Цвет")
    model = ProductModel(category_id=category.id, brand_id=brand.id, name="Vapor")
    customer = Customer(telegram_id=601, name="Пётр", username="petr")
    shop_session.add_all([model, customer])
    await shop_session.flush()
    batch = await _batch(shop_session, city, model, remaining=2, signature="vapor")
    await _bind(shop_session, batch.variant_id, size, "L")
    await _bind(shop_session, batch.variant_id, color, "чёрный")
    reservation = _reserve(batch, customer, 1, 12)
    shop_session.add(reservation)
    await shop_session.flush()
    reservation.order_no = reservation.id
    await shop_session.flush()

    view = (await OrdersRepository(shop_session).waiting())[0]

    assert view.title == "Перчатки · Bauer · Vapor · L · чёрный"
    assert view.lines == ("Размер: L", "Цвет: чёрный")


async def test_shop_title_skips_standard_model_and_values(shop_session):
    city = ShopCity(name="Магазин")
    brand = Brand(name="CCM")
    shop_session.add_all([city, brand])
    await shop_session.flush()
    category = await shop_session.scalar(select(Category).where(Category.name == "Термо"))
    assert category is not None
    size = await _attribute(shop_session, category.id, "Размер")
    color = await _attribute(shop_session, category.id, "Цвет")
    model = ProductModel(category_id=category.id, brand_id=brand.id, name="Стандарт")
    customer = Customer(telegram_id=602, name="Олег", username=None)
    shop_session.add_all([model, customer])
    await shop_session.flush()
    batch = await _batch(shop_session, city, model, remaining=1, signature="thermo")
    await _bind(shop_session, batch.variant_id, size, "L")
    await _bind(shop_session, batch.variant_id, color, "STANDARD")
    reservation = _reserve(batch, customer, 1, 13)
    shop_session.add(reservation)
    await shop_session.flush()
    reservation.order_no = reservation.id
    await shop_session.flush()

    view = (await OrdersRepository(shop_session).waiting())[0]

    assert view.title == "Термо · CCM · L"
    assert view.lines == ("Размер: L",)


async def test_shop_title_hides_standard_brand_and_color(shop_session):
    """Фирма и цвет «Стандарт» не попадают ни в заголовок, ни в строки."""
    city = ShopCity(name="Магазин")
    brand = Brand(name="Стандарт")
    category = Category(name="Грип-лента и ручки", position=20, section="accessories")
    shop_session.add_all([city, brand, category])
    await shop_session.flush()
    color = CategoryAttribute(category_id=category.id, name="Цвет", position=0)
    model = ProductModel(category_id=category.id, brand_id=brand.id, name="Ручка")
    customer = Customer(telegram_id=603, name="Максим", username="maxim")
    shop_session.add_all([color, model, customer])
    await shop_session.flush()
    batch = await _batch(shop_session, city, model, remaining=1, signature="grip")
    await _bind(shop_session, batch.variant_id, color, "Стандарт")
    reservation = _reserve(batch, customer, 1, 14)
    shop_session.add(reservation)
    await shop_session.flush()
    reservation.order_no = reservation.id
    await shop_session.flush()

    view = (await OrdersRepository(shop_session).waiting())[0]

    assert view.title == "Грип-лента и ручки · Ручка"
    assert "Стандарт" not in view.title
    assert view.lines == ()
    assert "Цвет: Стандарт" not in view.lines
