from decimal import Decimal

import pytest
from sqlalchemy import func, select

from db.shop_models import (
    AttributeValue,
    Brand,
    Category,
    CategoryAttribute,
    Customer,
    ProductModel,
    ReservationStatus,
    ShopBatch,
    ShopCity,
    ShopReservation,
    Variant,
    VariantValue,
)
from repositories.catalog_writer import CatalogWriter, CategorySectionError, Change
from services.import_schema import ImportRow, RowError

pytestmark = pytest.mark.asyncio

_TRACKED = (Brand, ProductModel, AttributeValue, Variant, VariantValue, ShopBatch)


def _stick(*, quantity: int, price: int) -> ImportRow:
    return ImportRow(
        category="Клюшки",
        brand="Bauer",
        model="Flylite",
        attributes={"Хват": "левый", "Цвет": "белый", "Флекс": "70", "Загиб": "P92"},
        quantity=quantity,
        price=price,
    )


async def _city(session) -> ShopCity:
    city = ShopCity(name="Казань")
    session.add(city)
    await session.flush()
    return city


async def _ids(session) -> dict[str, list[int]]:
    found: dict[str, list[int]] = {}
    for model in _TRACKED:
        found[model.__tablename__] = list(
            await session.scalars(select(model.id).order_by(model.id))
        )
    return found


async def _values_by_attribute(session, category_id: int) -> dict[str, str]:
    rows = (
        await session.execute(
            select(CategoryAttribute.name, AttributeValue.value)
            .join(AttributeValue, AttributeValue.attribute_id == CategoryAttribute.id)
            .where(CategoryAttribute.category_id == category_id)
            .order_by(CategoryAttribute.position, AttributeValue.value)
        )
    ).all()
    return {name: value for name, value in rows}


def _reserve(batch: ShopBatch, customer: Customer, quantity: int, status: ReservationStatus) -> ShopReservation:
    return ShopReservation(
        batch_id=batch.id,
        customer_id=customer.id,
        quantity=quantity,
        unit_price=Decimal(batch.sell_price),
        status=status,
    )


async def test_upsert_creates_brand_model_values_variant_and_batch(shop_session):
    city = await _city(shop_session)
    writer = CatalogWriter(shop_session, city)

    result = await writer.upsert(_stick(quantity=4, price=12990))

    assert result == Change(created=True, old_qty=0, new_qty=4, old_price=0, new_price=12990)

    brand = await shop_session.scalar(select(Brand).where(Brand.name == "Bauer"))
    category = await shop_session.scalar(select(Category).where(Category.name == "Клюшки"))
    assert brand is not None
    assert category is not None
    model = await shop_session.scalar(
        select(ProductModel).where(
            ProductModel.category_id == category.id,
            ProductModel.brand_id == brand.id,
            ProductModel.name == "Flylite",
        )
    )
    assert model is not None
    assert await _values_by_attribute(shop_session, category.id) == {
        "Хват": "левый",
        "Цвет": "белый",
        "Флекс": "70",
        "Загиб": "P92",
    }

    variant = await shop_session.scalar(select(Variant).where(Variant.model_id == model.id))
    assert variant is not None
    links = (
        await shop_session.scalars(select(VariantValue).where(VariantValue.variant_id == variant.id))
    ).all()
    assert len(links) == 4
    assert variant.signature == CatalogWriter.variant_signature(
        [(link.attribute_id, link.value_id) for link in links]
    )

    batch = await shop_session.scalar(
        select(ShopBatch).where(
            ShopBatch.variant_id == variant.id,
            ShopBatch.city_id == city.id,
        )
    )
    assert batch is not None
    assert batch.remaining_quantity == 4
    assert batch.quantity_in == 4
    assert int(Decimal(batch.sell_price)) == 12990
    assert await _ids(shop_session) == {
        "brands": [brand.id],
        "models": [model.id],
        "attribute_values": sorted(link.value_id for link in links),
        "variants": [variant.id],
        "variant_values": sorted(link.id for link in links),
        "batches": [batch.id],
    }


async def test_repeat_upsert_does_not_duplicate(shop_session):
    city = await _city(shop_session)
    writer = CatalogWriter(shop_session, city)
    row = _stick(quantity=4, price=12990)
    first = await writer.upsert(row)
    before = await _ids(shop_session)

    second = await writer.upsert(row)

    assert first == Change(created=True, old_qty=0, new_qty=4, old_price=0, new_price=12990)
    assert second == Change(created=False, old_qty=4, new_qty=4, old_price=12990, new_price=12990)
    assert await _ids(shop_session) == before
    batch = await shop_session.scalar(select(ShopBatch))
    assert batch is not None
    assert batch.remaining_quantity == 4
    assert int(Decimal(batch.sell_price)) == 12990


async def test_upsert_overwrites_price_and_quantity(shop_session):
    city = await _city(shop_session)
    writer = CatalogWriter(shop_session, city)
    await writer.upsert(_stick(quantity=4, price=12990))
    batch_id = await shop_session.scalar(select(ShopBatch.id))

    result = await writer.upsert(_stick(quantity=2, price=9900))

    assert result == Change(created=False, old_qty=4, new_qty=2, old_price=12990, new_price=9900)
    batches = (await shop_session.scalars(select(ShopBatch))).all()
    assert len(batches) == 1
    batch = batches[0]
    assert batch.id == batch_id
    assert batch.remaining_quantity == 2
    assert batch.quantity_in == 4
    assert int(Decimal(batch.sell_price)) == 9900


async def test_upsert_rejects_quantity_below_waiting_reservations(shop_session):
    city = await _city(shop_session)
    writer = CatalogWriter(shop_session, city)
    await writer.upsert(_stick(quantity=10, price=12000))
    batch = await shop_session.scalar(select(ShopBatch))
    assert batch is not None
    customer = Customer(telegram_id=501, name="Иван")
    shop_session.add(customer)
    await shop_session.flush()
    shop_session.add_all(
        [
            _reserve(batch, customer, 1, ReservationStatus.WAITING),
            _reserve(batch, customer, 3, ReservationStatus.WAITING),
            _reserve(batch, customer, 5, ReservationStatus.SOLD),
            _reserve(batch, customer, 2, ReservationStatus.CANCELLED),
        ]
    )
    await shop_session.flush()

    result = await writer.upsert(_stick(quantity=3, price=5000))

    assert result == RowError(0, "на листе 3 шт, в бронях 4")
    assert batch.remaining_quantity == 10
    assert batch.quantity_in == 10
    assert int(Decimal(batch.sell_price)) == 12000
    held = await shop_session.scalar(
        select(func.coalesce(func.sum(ShopReservation.quantity), 0)).where(
            ShopReservation.batch_id == batch.id,
            ShopReservation.status == ReservationStatus.WAITING,
        )
    )
    assert int(held or 0) == 4
    assert await shop_session.scalar(select(func.count()).select_from(ShopBatch)) == 1


async def test_ensure_category_creates_gear_category_with_attributes(shop_session):
    city = await _city(shop_session)
    writer = CatalogWriter(shop_session, city)

    created = await writer.ensure_category("Гамаши", "gear", ("Размер", "Цвет"))

    saved = await shop_session.scalar(select(Category).where(Category.name == "Гамаши"))
    assert saved is not None
    assert saved.id == created.id
    assert saved.section == "gear"
    assert saved.position == 11
    attributes = (
        await shop_session.scalars(
            select(CategoryAttribute)
            .where(CategoryAttribute.category_id == saved.id)
            .order_by(CategoryAttribute.position)
        )
    ).all()
    assert [(item.name, item.position) for item in attributes] == [("Размер", 0), ("Цвет", 1)]
    assert await shop_session.scalar(select(func.count()).select_from(Category)) == 12


async def test_find_category_ignores_case_and_does_not_create(shop_session):
    city = await _city(shop_session)
    writer = CatalogWriter(shop_session, city)
    before = await shop_session.scalar(select(func.count()).select_from(Category))

    found = await writer.find_category("шлемы")
    ensured = await writer.ensure_category("шлемы", "gear", ("Размер",))

    assert found is not None
    assert found.name == "Шлемы"
    assert found.section == "gear"
    assert ensured.id == found.id
    assert ensured.name == "Шлемы"
    assert await shop_session.scalar(select(func.count()).select_from(Category)) == before


async def test_upsert_finds_category_ignoring_case(shop_session):
    city = await _city(shop_session)
    writer = CatalogWriter(shop_session, city)
    row = _stick(quantity=1, price=1000)
    folded = ImportRow(
        category="клюшки",
        brand=row.brand,
        model=row.model,
        attributes=row.attributes,
        quantity=row.quantity,
        price=row.price,
    )

    result = await writer.upsert(folded)

    assert result == Change(created=True, old_qty=0, new_qty=1, old_price=0, new_price=1000)
    names = list(await shop_session.scalars(select(Category.name)))
    assert "клюшки" not in names
    assert names.count("Клюшки") == 1


async def test_ensure_category_rejects_foreign_section(shop_session):
    city = await _city(shop_session)
    writer = CatalogWriter(shop_session, city)

    with pytest.raises(CategorySectionError, match="Аксессуары") as caught:
        await writer.ensure_category("Аксессуары", "gear", ("Размер",))

    assert caught.value.name == "Аксессуары"
    assert caught.value.section == "accessories"
    assert caught.value.expected == "gear"
    section = await shop_session.scalar(
        select(Category.section).where(Category.name == "Аксессуары")
    )
    assert section == "accessories"
    attributes = await shop_session.scalar(
        select(func.count())
        .select_from(CategoryAttribute)
        .join(Category, CategoryAttribute.category_id == Category.id)
        .where(Category.name == "Аксессуары")
    )
    assert attributes == 0
