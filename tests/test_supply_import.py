import json
from decimal import Decimal

import pytest
from sqlalchemy import func, select

from db.shop_models import (
    AttributeValue,
    Brand,
    Category,
    ImportHistory,
    ProductModel,
    ShopBatch,
    ShopCity,
    Variant,
)
from repositories.catalog_writer import CatalogWriter
from services.import_history import ImportHistoryService
from services.import_schema import GearSchema, ImportRow, RowError, SticksSchema
from services.sheet_import import ImportPreview
from services.supply_import import SupplyImporter

pytestmark = pytest.mark.asyncio

_TRACKED = (Brand, ProductModel, Variant, ShopBatch, AttributeValue)

FLY = "Bauer Flylite, Хват левый, Цвет белый, Флекс 70, Загиб P92"
WAR = "Warrior Alpha, Хват правый, Цвет чёрный, Флекс 75, Загиб P28"

SHEET = """\
Фирма,Модель,Хват,Флекс,Загиб,Цвет,Количество,Цена продажи
Bauer,Flylite,левый,70,P92,белый,2,12990
Bauer,Flylite,левый,70,P92,белый,3,12990
Bauer,Flylite,левый,70,P92,белый,2,9900
Warrior,Alpha,правый,75,P28,чёрный,1,8000
Warrior,Alpha,правый,75,P28,чёрный,2,8000
"""

HEADER_ONLY = """\
Фирма,Модель,Хват,Флекс,Загиб,Цвет,Количество,Цена продажи
"""

NO_BRAND = """\
Фирма,Модель,Хват,Флекс,Загиб,Цвет,Количество,Цена продажи
,Flylite,левый,70,P92,белый,2,9900
,Jetspeed,правый,85,P28,чёрный,3,15000
"""

X5_SPLIT = """\
Фирма,Модель,Хват,Флекс,Загиб,Цвет,Количество,Цена продажи
Bauer,X5,левый,70,P92,2 чёрный,4,10000
"""

HELMET_TYPO = """\
Категория,Фирма,Модель,Размер,Количество,Цена продажи
Шлем,Bauer,Re-Akt,M,1,12000
Шлем,CCM,Tacks,L,1,11000
"""

SUPPLY = ImportPreview(
    created_count=2,
    updated_count=1,
    zeroed_count=0,
    errors=[],
    changes=[
        f"{FLY}: +5 шт (было 4 → стало 9), 12990 ₽",
        f"{FLY}: +2 шт (было 0 → стало 2), 9900 ₽",
        f"{WAR}: +3 шт (было 0 → стало 3), 8000 ₽",
    ],
)


def _importer(session, city: ShopCity) -> SupplyImporter:
    return SupplyImporter(SticksSchema("1"), CatalogWriter(session, city))


def _gear_importer(session, city: ShopCity) -> SupplyImporter:
    return SupplyImporter(GearSchema("1"), CatalogWriter(session, city))


async def _stock(session) -> list[tuple]:
    rows = (
        await session.execute(
            select(
                Category.name,
                Category.section,
                Brand.name,
                ProductModel.name,
                ShopBatch.remaining_quantity,
                ShopBatch.quantity_in,
                ShopBatch.sell_price,
            )
            .join(ProductModel, ProductModel.category_id == Category.id)
            .join(Brand, Brand.id == ProductModel.brand_id)
            .join(Variant, Variant.model_id == ProductModel.id)
            .join(ShopBatch, ShopBatch.variant_id == Variant.id)
            .order_by(Category.name, Brand.name, ProductModel.name, ShopBatch.id)
        )
    ).all()
    return [
        (category, section, brand, model, remaining, quantity_in, int(Decimal(price)))
        for category, section, brand, model, remaining, quantity_in, price in rows
    ]


async def _totals(session) -> dict[str, int]:
    found: dict[str, int] = {}
    for model in _TRACKED:
        found[model.__tablename__] = int(
            await session.scalar(select(func.count()).select_from(model)) or 0
        )
    return found


async def _history_count(session) -> int:
    return int(await session.scalar(select(func.count()).select_from(ImportHistory)) or 0)


async def _batch(session, model_name: str) -> ShopBatch:
    batch = await session.scalar(
        select(ShopBatch)
        .join(Variant, ShopBatch.variant_id == Variant.id)
        .join(ProductModel, Variant.model_id == ProductModel.id)
        .where(ProductModel.name == model_name)
        .order_by(ShopBatch.id)
    )
    assert batch is not None
    return batch


async def _batches(session, model_name: str) -> list[ShopBatch]:
    rows = await session.scalars(
        select(ShopBatch)
        .join(Variant, ShopBatch.variant_id == Variant.id)
        .join(ProductModel, Variant.model_id == ProductModel.id)
        .where(ProductModel.name == model_name)
        .order_by(ShopBatch.id)
    )
    return list(rows.all())


async def _seed(session) -> ShopCity:
    city = ShopCity(name="Казань")
    session.add(city)
    await session.flush()
    writer = CatalogWriter(session, city)
    await writer.upsert(
        ImportRow(
            category="Клюшки",
            brand="Bauer",
            model="Flylite",
            attributes={"Хват": "левый", "Цвет": "белый", "Флекс": "70", "Загиб": "P92"},
            quantity=4,
            price=12990,
        )
    )
    await writer.upsert(
        ImportRow(
            category="Клюшки",
            brand="CCM",
            model="Jetspeed",
            attributes={"Хват": "правый", "Цвет": "чёрный", "Флекс": "85", "Загиб": "P28"},
            quantity=3,
            price=15000,
        )
    )
    await writer.ensure_category("Шлемы", "gear", ("Размер",))
    await writer.upsert(
        ImportRow(
            category="Шлемы",
            brand="Bauer",
            model="Hyperlite",
            attributes={"Размер": "M"},
            quantity=2,
            price=14000,
        )
    )
    await session.flush()
    return city


async def test_preview_reports_supply_and_leaves_database_untouched(shop_session):
    city = await _seed(shop_session)
    before_stock = await _stock(shop_session)
    before_totals = await _totals(shop_session)

    preview = await _importer(shop_session, city).preview(SHEET)

    assert preview == SUPPLY
    assert await _stock(shop_session) == before_stock
    assert await _totals(shop_session) == before_totals
    assert await _history_count(shop_session) == 0


async def test_apply_sums_same_price_and_adds_without_zeroing(shop_session):
    city = await _seed(shop_session)
    fly = await _batch(shop_session, "Flylite")

    result = await _importer(shop_session, city).apply(SHEET, applied_by=41)

    assert result == SUPPLY
    fly_batches = await _batches(shop_session, "Flylite")
    assert fly_batches[0].id == fly.id
    assert [
        (item.remaining_quantity, item.quantity_in, int(Decimal(item.sell_price)))
        for item in fly_batches
    ] == [
        (9, 9, 12990),
        (2, 2, 9900),
    ]
    alpha = await _batch(shop_session, "Alpha")
    assert alpha.remaining_quantity == 3
    assert alpha.quantity_in == 3
    jet = await _batch(shop_session, "Jetspeed")
    assert jet.remaining_quantity == 3
    assert jet.quantity_in == 3
    assert int(Decimal(jet.sell_price)) == 15000

    history = (await ImportHistoryService(shop_session).list_recent(limit=1))[0]
    assert history.applied_by == 41
    assert history.sheet_name == "Клюшки"
    assert history.summary == "📥 +10 шт / новых партий 2"
    assert json.loads(history.snapshot_json) == {
        "version": 2,
        "mode": "supply",
        "created_batch_ids": [fly_batches[1].id, alpha.id],
        "updated_batches": [],
        "added_batches": [{"batch_id": fly.id, "qty": 5}],
    }


async def test_blank_sheets_do_not_write_or_record_history(shop_session):
    city = await _seed(shop_session)
    before = await _stock(shop_session)
    importer = _importer(shop_session, city)

    empty = await importer.apply("")
    assert empty == ImportPreview(0, 0, 0, [RowError(1, "таблица пустая")], [])

    header = await importer.apply(HEADER_ONLY)
    assert header == ImportPreview(
        0,
        0,
        0,
        [RowError(1, "лист пустой: только заголовок — раздел не трогаю")],
        [],
    )

    invalid = await importer.apply(NO_BRAND)
    assert invalid.created_count == 0
    assert invalid.updated_count == 0
    assert invalid.zeroed_count == 0
    assert invalid.changes == []
    assert invalid.errors == [
        RowError(2, "пустой столбец «фирма»"),
        RowError(3, "пустой столбец «фирма»"),
        RowError(0, "ни одна строка не прочиталась — поступление пропущено"),
    ]

    assert await _stock(shop_session) == before
    assert await _history_count(shop_session) == 0


async def test_revert_supply_restores_original_stock(shop_session):
    city = await _seed(shop_session)
    before = await _stock(shop_session)

    await _importer(shop_session, city).apply(SHEET, applied_by=41)
    history = (await ImportHistoryService(shop_session).list_recent(limit=1))[0]
    reverted = await ImportHistoryService(shop_session).revert_import(history.id)

    assert reverted == {
        "restored_batches": 1,
        "deleted_batches": 2,
        "protected_reservations": 0,
        "shortfall": 0,
    }
    assert await _stock(shop_session) == before


async def test_preview_warns_about_new_category_without_writing(shop_session):
    city = await _seed(shop_session)
    before_stock = await _stock(shop_session)
    before_names = list(await shop_session.scalars(select(Category.name).order_by(Category.id)))

    preview = await _gear_importer(shop_session, city).preview(HELMET_TYPO)

    assert preview.created_count == 2
    assert preview.updated_count == 0
    assert preview.zeroed_count == 0
    assert preview.new_categories == ["Шлем"]
    assert preview.typo_hints == [("Шлем", "Шлемы")]
    assert await _stock(shop_session) == before_stock
    assert list(await shop_session.scalars(select(Category.name).order_by(Category.id))) == before_names
    assert await _history_count(shop_session) == 0


async def test_standard_color_is_rejected_and_other_stock_stays(shop_session):
    city = await _seed(shop_session)

    result = await _importer(shop_session, city).apply(X5_SPLIT, applied_by=7)

    assert result.created_count == 1
    assert result.updated_count == 0
    assert result.zeroed_count == 0
    assert result.errors == [RowError(2, "у модели есть цвета, укажите цвет")]
    assert result.changes == [
        "Bauer X5, Хват левый, Цвет чёрный, Флекс 70, Загиб P92: +2 шт (было 0 → стало 2), 10000 ₽"
    ]
    assert await _stock(shop_session) == [
        ("Клюшки", "sticks", "Bauer", "Flylite", 4, 4, 12990),
        ("Клюшки", "sticks", "Bauer", "X5", 2, 2, 10000),
        ("Клюшки", "sticks", "CCM", "Jetspeed", 3, 3, 15000),
        ("Шлемы", "gear", "Bauer", "Hyperlite", 2, 2, 14000),
    ]
