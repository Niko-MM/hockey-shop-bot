"""Остаток витрины: брони waiting, скрытые категории, партия без полей, фото цвета."""

from decimal import Decimal

import pytest
from sqlalchemy import event, select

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
    Variant,
    VariantValue,
)
from services.catalog.stock import StockLoader

pytestmark = pytest.mark.asyncio


async def _category(session, name: str) -> Category:
    category = await session.scalar(select(Category).where(Category.name == name))
    assert category is not None
    return category


async def _offer(
    session,
    category: Category,
    *,
    brand: Brand,
    city: ShopCity,
    model_name: str,
    remaining: int,
    price: str = "15000.00",
    photo: str | None = None,
    fields: list[tuple[str, str]] | None = None,
) -> tuple[ShopBatch, dict[str, tuple[int, int]]]:
    """Партия и {имя поля: (id поля, id значения)}. fields пустой — значений нет.

    photo — общее фото модели в model_photos, не колонка models.photo_file_id.
    """
    model = ProductModel(
        category_id=category.id,
        brand_id=brand.id,
        name=model_name,
    )
    session.add(model)
    await session.flush()
    if photo is not None:
        session.add(
            ModelPhoto(model_id=model.id, value_id=None, file_id=photo, position=0)
        )
    variant = Variant(model_id=model.id, signature=model_name)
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
    batch = ShopBatch(
        variant_id=variant.id,
        city_id=city.id,
        sell_price=Decimal(price),
        quantity_in=remaining,
        remaining_quantity=remaining,
    )
    session.add(batch)
    await session.flush()
    return batch, links


def _hold(batch: ShopBatch, customer: Customer, status: ReservationStatus, quantity: int):
    return ShopReservation(
        batch_id=batch.id,
        customer_id=customer.id,
        quantity=quantity,
        unit_price=Decimal(batch.sell_price),
        status=status,
    )


async def test_waiting_reservations_reduce_free(shop_session):
    """Две брони waiting суммируются. Продажа и отмена free не уменьшают, нулевой остаток пропадает."""
    sticks = await _category(shop_session, "Клюшки")
    helmets = await _category(shop_session, "Шлемы")
    sticks.section = "sticks"
    helmets.section = "gear"
    city = ShopCity(name="Казань")
    brand = Brand(name="Bauer")
    customer = Customer(telegram_id=501, name="Иван")
    shop_session.add_all([city, brand, customer])
    await shop_session.flush()
    stocked, links = await _offer(
        shop_session,
        sticks,
        brand=brand,
        city=city,
        model_name="Flylite",
        remaining=10,
        price="12990.00",
        photo="AgAC_fly",
        fields=[("Флекс", "70"), ("Загиб", "P28")],
    )
    sold_out, _empty = await _offer(
        shop_session,
        sticks,
        brand=brand,
        city=city,
        model_name="Nexus",
        remaining=2,
    )
    bare, bare_links = await _offer(
        shop_session,
        sticks,
        brand=brand,
        city=city,
        model_name="Без полей",
        remaining=1,
        price="1000.00",
    )
    other, _gear_links = await _offer(
        shop_session,
        helmets,
        brand=brand,
        city=city,
        model_name="Re-Akt",
        remaining=3,
    )
    shop_session.add_all(
        [
            _hold(stocked, customer, ReservationStatus.WAITING, 3),
            _hold(stocked, customer, ReservationStatus.WAITING, 2),
            _hold(stocked, customer, ReservationStatus.SOLD, 6),
            _hold(stocked, customer, ReservationStatus.CANCELLED, 4),
            _hold(sold_out, customer, ReservationStatus.WAITING, 2),
        ]
    )
    await shop_session.flush()
    queries: list[str] = []

    def _capture(state) -> None:
        queries.append(str(state.statement))

    event.listen(shop_session.sync_session, "do_orm_execute", _capture)
    try:
        items = await StockLoader().load(shop_session, "sticks")
    finally:
        event.remove(shop_session.sync_session, "do_orm_execute", _capture)

    assert len(queries) == 2
    by_batch = {item.batch_id: item for item in items}
    assert set(by_batch) == {stocked.id, bare.id}
    assert other.id not in by_batch
    assert sold_out.id not in by_batch
    item = by_batch[stocked.id]
    flex_id, flex_value = links["Флекс"]
    curve_id, curve_value = links["Загиб"]
    assert item.free == 5
    assert item.price == 12990
    assert item.photo_file_id == "AgAC_fly"
    assert item.photo_file_ids == ("AgAC_fly",)
    assert item.category_name == "Клюшки"
    assert item.brand_name == "Bauer"
    assert item.model_name == "Flylite"
    assert item.values == {
        flex_id: (flex_value, "Флекс", "70"),
        curve_id: (curve_value, "Загиб", "P28"),
    }
    assert bare_links == {}
    assert by_batch[bare.id].values == {}
    assert by_batch[bare.id].free == 1
    assert by_batch[bare.id].price == 1000
    assert by_batch[bare.id].photo_file_id is None
    assert by_batch[bare.id].photo_file_ids == ()


async def test_hidden_category_is_skipped(shop_session):
    """Скрытая категория того же раздела не попадает в остаток, видимая — попадает."""
    sticks = await _category(shop_session, "Клюшки")
    hidden = await _category(shop_session, "Термо")
    sticks.section = "sticks"
    hidden.section = "sticks"
    hidden.is_hidden = True
    city = ShopCity(name="Казань")
    brand = Brand(name="Bauer")
    shop_session.add_all([city, brand])
    await shop_session.flush()
    visible, _links = await _offer(
        shop_session,
        sticks,
        brand=brand,
        city=city,
        model_name="Flylite",
        remaining=2,
    )
    secret, _secret_links = await _offer(
        shop_session,
        hidden,
        brand=brand,
        city=city,
        model_name="Base",
        remaining=4,
    )

    items = await StockLoader().load(shop_session, "sticks")

    ids = {item.batch_id for item in items}
    assert visible.id in ids
    assert secret.id not in ids


async def test_photo_prefers_color_then_model(shop_session):
    """Два фото цвета идут по position, photo_file_id — первое.

    У цвета без снимков берутся общие фото модели. Нет ни тех, ни других — () и None.
    Общее фото модели не подмешивается, когда у цвета есть свои.
    """
    sticks = await _category(shop_session, "Клюшки")
    sticks.section = "sticks"
    city = ShopCity(name="Казань")
    brand = Brand(name="Bauer")
    shop_session.add_all([city, brand])
    await shop_session.flush()
    black, black_links = await _offer(
        shop_session,
        sticks,
        brand=brand,
        city=city,
        model_name="Vapor",
        remaining=2,
        fields=[("Цвет", "чёрный")],
    )
    white, _white_links = await _offer(
        shop_session,
        sticks,
        brand=brand,
        city=city,
        model_name="Supreme",
        remaining=1,
        fields=[("Цвет", "белый")],
    )
    plain, _plain_links = await _offer(
        shop_session,
        sticks,
        brand=brand,
        city=city,
        model_name="Alpha",
        remaining=1,
        fields=[("Цвет", "синий")],
    )
    black_variant = await shop_session.get(Variant, black.variant_id)
    white_variant = await shop_session.get(Variant, white.variant_id)
    assert black_variant is not None and white_variant is not None
    shop_session.add_all(
        [
            ModelPhoto(
                model_id=black_variant.model_id,
                value_id=black_links["Цвет"][1],
                file_id="color-second",
                position=1,
            ),
            ModelPhoto(
                model_id=black_variant.model_id,
                value_id=black_links["Цвет"][1],
                file_id="color-first",
                position=0,
            ),
            ModelPhoto(
                model_id=black_variant.model_id,
                value_id=None,
                file_id="model-ignored",
                position=0,
            ),
            ModelPhoto(
                model_id=white_variant.model_id,
                value_id=None,
                file_id="model-second",
                position=1,
            ),
            ModelPhoto(
                model_id=white_variant.model_id,
                value_id=None,
                file_id="model-first",
                position=0,
            ),
        ]
    )
    await shop_session.flush()

    items = await StockLoader().load(shop_session, "sticks")

    by_batch = {item.batch_id: item for item in items}
    assert by_batch[black.id].photo_file_ids == ("color-first", "color-second")
    assert by_batch[black.id].photo_file_id == "color-first"
    assert by_batch[white.id].photo_file_ids == ("model-first", "model-second")
    assert by_batch[white.id].photo_file_id == "model-first"
    assert by_batch[plain.id].photo_file_ids == ()
    assert by_batch[plain.id].photo_file_id is None


async def test_batches_carry_category_position(shop_session):
    """Две категории формы с разным position отдают его своим партиям."""
    gloves = await _category(shop_session, "Перчатки")
    pants = await _category(shop_session, "Трусы")
    gloves.section = "gear"
    pants.section = "gear"
    gloves.position = 4
    pants.position = 1
    city = ShopCity(name="Казань")
    brand = Brand(name="Bauer")
    shop_session.add_all([city, brand])
    await shop_session.flush()
    glove_batch, _glove_links = await _offer(
        shop_session,
        gloves,
        brand=brand,
        city=city,
        model_name="Vapor",
        remaining=2,
    )
    pants_batch, _pants_links = await _offer(
        shop_session,
        pants,
        brand=brand,
        city=city,
        model_name="HP",
        remaining=1,
    )

    items = await StockLoader().load(shop_session, "gear")

    by_batch = {item.batch_id: item for item in items}
    assert by_batch[glove_batch.id].category_position == 4
    assert by_batch[pants_batch.id].category_position == 1
