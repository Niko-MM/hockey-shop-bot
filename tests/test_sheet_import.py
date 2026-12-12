import json
from decimal import Decimal

import pytest
from sqlalchemy import func, select

from db.shop_models import (
    AttributeValue,
    Brand,
    Category,
    Customer,
    ProductModel,
    ReservationStatus,
    ShopBatch,
    ShopCity,
    ShopReservation,
    Variant,
)
from repositories.catalog_writer import CatalogWriter
from services.import_history import ImportHistoryService
from services.import_schema import (
    AccessoriesSchema,
    GearSchema,
    ImportRow,
    RowError,
    SticksSchema,
)
from services.sheet_import import ImportPreview, SheetImporter

pytestmark = pytest.mark.asyncio

_TRACKED = (Brand, ProductModel, Variant, ShopBatch, AttributeValue)

FLY = "Bauer Flylite, Хват левый, Цвет белый, Флекс 70, Загиб P92"
JET = "CCM Jetspeed, Хват правый, Загиб P28, Флекс 85, Цвет чёрный"
WAR = "Warrior Alpha, Хват правый, Цвет чёрный, Флекс 75, Загиб P28"

SHEET = """\
Фирма,Модель,Хват,Флекс,Загиб,Цвет,Количество,Цена продажи,Комментарий
Bauer,Flylite,левый,70,P92,белый,2,9900,уценка
Warrior,Alpha,правый,75,P28,чёрный,1,8000,
"""

SAME_FLY = """\
Фирма,Модель,Хват,Флекс,Загиб,Цвет,Количество,Цена продажи
Bauer,Flylite,левый,70,P92,белый,4,12990
"""


def _stick(
    brand: str,
    model: str,
    grip: str,
    flex: str,
    color: str,
    curve: str,
    quantity: int,
    price: int,
) -> ImportRow:
    return ImportRow(
        category="Клюшки",
        brand=brand,
        model=model,
        attributes={"Хват": grip, "Цвет": color, "Флекс": flex, "Загиб": curve},
        quantity=quantity,
        price=price,
    )


def _importer(session, city: ShopCity) -> SheetImporter:
    return SheetImporter(SticksSchema("1"), CatalogWriter(session, city))


def _gear_importer(session, city: ShopCity) -> SheetImporter:
    return SheetImporter(GearSchema("1"), CatalogWriter(session, city))


def _accessories_importer(session, city: ShopCity) -> SheetImporter:
    return SheetImporter(AccessoriesSchema("1"), CatalogWriter(session, city))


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


async def _batch(session, model_name: str) -> ShopBatch:
    batch = await session.scalar(
        select(ShopBatch)
        .join(Variant, ShopBatch.variant_id == Variant.id)
        .join(ProductModel, Variant.model_id == ProductModel.id)
        .where(ProductModel.name == model_name)
    )
    assert batch is not None
    return batch


async def _seed(session) -> ShopCity:
    city = ShopCity(name="Казань")
    session.add(city)
    await session.flush()
    sticks = await session.scalar(select(Category).where(Category.name == "Клюшки"))
    assert sticks is not None
    sticks.section = "sticks"
    writer = CatalogWriter(session, city)
    await writer.upsert(_stick("Bauer", "Flylite", "левый", "70", "белый", "P92", 4, 12990))
    await writer.upsert(_stick("CCM", "Jetspeed", "правый", "85", "чёрный", "P28", 3, 15000))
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


async def test_preview_reports_counts_and_leaves_database_untouched(shop_session):
    city = await _seed(shop_session)
    before_stock = await _stock(shop_session)
    before_totals = await _totals(shop_session)

    preview = await _importer(shop_session, city).preview(SHEET)

    assert preview == ImportPreview(
        created_count=1,
        updated_count=1,
        zeroed_count=1,
        errors=[],
        changes=[
            f"{FLY}: 4 → 2 шт, 12990 → 9900 ₽",
            f"{WAR}: 0 → 1 шт, 0 → 8000 ₽",
            f"{JET}: 3 → 0 шт",
        ],
    )
    assert await _stock(shop_session) == before_stock
    assert await _totals(shop_session) == before_totals


async def test_apply_updates_batches_and_zeroes_missing_variant(shop_session):
    city = await _seed(shop_session)
    jet = await _batch(shop_session, "Jetspeed")
    fly = await _batch(shop_session, "Flylite")
    customer = Customer(telegram_id=501, name="Иван")
    shop_session.add(customer)
    await shop_session.flush()
    shop_session.add(
        ShopReservation(
            batch_id=jet.id,
            customer_id=customer.id,
            quantity=1,
            unit_price=Decimal(15000),
            status=ReservationStatus.SOLD,
        )
    )
    await shop_session.flush()

    result = await _importer(shop_session, city).apply(SHEET)

    assert result.created_count == 1
    assert result.updated_count == 1
    assert result.zeroed_count == 1
    assert result.errors == []

    saved_jet = await shop_session.get(ShopBatch, jet.id)
    assert saved_jet is not None
    assert saved_jet.variant_id == jet.variant_id
    assert saved_jet.remaining_quantity == 0
    assert saved_jet.quantity_in == 3
    assert int(Decimal(saved_jet.sell_price)) == 15000

    saved_fly = await shop_session.get(ShopBatch, fly.id)
    assert saved_fly is not None
    assert saved_fly.remaining_quantity == 2
    assert saved_fly.quantity_in == 4
    assert int(Decimal(saved_fly.sell_price)) == 9900

    assert await _stock(shop_session) == [
        ("Клюшки", "sticks", "Bauer", "Flylite", 2, 4, 9900),
        ("Клюшки", "sticks", "CCM", "Jetspeed", 0, 3, 15000),
        ("Клюшки", "sticks", "Warrior", "Alpha", 1, 1, 8000),
        ("Шлемы", "gear", "Bauer", "Hyperlite", 2, 2, 14000),
    ]
    assert await shop_session.scalar(select(func.count()).select_from(ShopReservation)) == 1
    assert await shop_session.get(Variant, jet.variant_id) is not None


async def test_apply_keeps_remaining_when_waiting_reservation_blocks_zero(shop_session):
    city = await _seed(shop_session)
    jet = await _batch(shop_session, "Jetspeed")
    customer = Customer(telegram_id=501, name="Иван")
    shop_session.add(customer)
    await shop_session.flush()
    shop_session.add(
        ShopReservation(
            batch_id=jet.id,
            customer_id=customer.id,
            quantity=2,
            unit_price=Decimal(15000),
            status=ReservationStatus.WAITING,
        )
    )
    await shop_session.flush()

    result = await _importer(shop_session, city).apply(SAME_FLY)

    assert result.created_count == 0
    assert result.updated_count == 0
    assert result.zeroed_count == 0
    assert result.errors == [RowError(0, f"{JET}: нет на листе, в бронях 2")]
    saved = await shop_session.get(ShopBatch, jet.id)
    assert saved is not None
    assert saved.remaining_quantity == 3
    assert await shop_session.get(Variant, jet.variant_id) is not None


TYPO_PRICE = """\
Фирма,Модель,Хват,Флекс,Загиб,Цвет,Количество,Цена продажи
Bauer,Flylite,левый,70,P92,белый,2,девять
CCM,Jetspeed,правый,85,P28,чёрный,3,15000
"""

FLY_WHITE = "Bauer Flylite, Хват левый, Загиб P92, Флекс 70, Цвет белый"
FLY_BLACK = "Bauer Flylite, Хват левый, Загиб P92, Флекс 70, Цвет чёрный"

NOTHING_READ = "ни одна строка не прочиталась — обнуление пропущено"

HEADER_ONLY = """\
Фирма,Модель,Хват,Флекс,Загиб,Цвет,Количество,Цена продажи
"""

NO_BRAND = """\
Фирма,Модель,Хват,Флекс,Загиб,Цвет,Количество,Цена продажи
,Flylite,левый,70,P92,белый,2,9900
,Jetspeed,правый,85,P28,чёрный,3,15000
"""

BLANK_MODEL = """\
Категория,Фирма,Модель,Размер,Количество,Цена продажи
Шлемы,Bauer,,L,1,abc
"""

GEAR_ACCESSORIES = """\
Категория,Фирма,Модель,Размер,Количество,Цена продажи
Аксессуары,CCM,Лента,L,1,500
"""

GEAR_FOREIGN_SECTION = """\
Категория,Фирма,Модель,Размер,Количество,Цена продажи
Гамаши,Bauer,Pro,L,1,3000
Перчатки,CCM,Tacks,10,2,7000
"""


async def test_header_only_sheet_keeps_stock(shop_session):
    city = await _seed(shop_session)
    before_stock = await _stock(shop_session)

    result = await _importer(shop_session, city).apply(HEADER_ONLY)

    assert result == ImportPreview(
        0, 0, 0, [RowError(1, "лист пустой: только заголовок — раздел не трогаю")], []
    )
    assert await _stock(shop_session) == before_stock


async def test_sheet_without_brands_skips_zeroing(shop_session):
    city = await _seed(shop_session)
    before_stock = await _stock(shop_session)

    result = await _importer(shop_session, city).apply(NO_BRAND)

    assert result.created_count == 0
    assert result.updated_count == 0
    assert result.zeroed_count == 0
    assert result.changes == []
    assert len(result.errors) == 3
    assert result.errors[-1] == RowError(0, NOTHING_READ)
    assert await _stock(shop_session) == before_stock


async def test_price_typo_keeps_every_variant_of_the_model(shop_session):
    city = await _seed(shop_session)
    await CatalogWriter(shop_session, city).upsert(
        _stick("Bauer", "Flylite", "левый", "70", "чёрный", "P92", 5, 11000)
    )
    await shop_session.flush()

    result = await _importer(shop_session, city).apply(TYPO_PRICE)

    assert result.created_count == 0
    assert result.updated_count == 0
    assert result.zeroed_count == 0
    assert result.errors == [
        RowError(2, "непонятная цена «девять»"),
        RowError(2, f"{FLY_WHITE}: не изменено: ошибка в строке 2"),
        RowError(2, f"{FLY_BLACK}: не изменено: ошибка в строке 2"),
    ]
    assert await _stock(shop_session) == [
        ("Клюшки", "sticks", "Bauer", "Flylite", 4, 4, 12990),
        ("Клюшки", "sticks", "Bauer", "Flylite", 5, 5, 11000),
        ("Клюшки", "sticks", "CCM", "Jetspeed", 3, 3, 15000),
        ("Шлемы", "gear", "Bauer", "Hyperlite", 2, 2, 14000),
    ]


async def test_blank_model_price_typo_keeps_standard(shop_session):
    city = await _seed(shop_session)
    await CatalogWriter(shop_session, city).upsert(
        ImportRow(
            category="Шлемы",
            brand="Bauer",
            model="Стандарт",
            attributes={"Размер": "L"},
            quantity=6,
            price=4000,
        )
    )
    await shop_session.flush()

    result = await _gear_importer(shop_session, city).apply(BLANK_MODEL)

    assert result.created_count == 0
    assert result.updated_count == 0
    assert result.zeroed_count == 0
    assert result.errors == [
        RowError(2, "непонятная цена «abc»"),
        RowError(0, NOTHING_READ),
    ]
    assert await _stock(shop_session) == [
        ("Клюшки", "sticks", "Bauer", "Flylite", 4, 4, 12990),
        ("Клюшки", "sticks", "CCM", "Jetspeed", 3, 3, 15000),
        ("Шлемы", "gear", "Bauer", "Hyperlite", 2, 2, 14000),
        ("Шлемы", "gear", "Bauer", "Стандарт", 6, 6, 4000),
    ]


ACCESSORY_TYPO = """\
Категория,Фирма,Наименование,Количество,Цена продажи
Ленты,Howies,Белая лента,10,триста
"""


async def test_accessory_price_typo_keeps_existing_stock(shop_session):
    city = await _seed(shop_session)
    writer = CatalogWriter(shop_session, city)
    await writer.ensure_category("Ленты", "accessories", ("Цвет",))
    await writer.upsert(
        ImportRow(
            category="Ленты",
            brand="Howies",
            model="Белая лента",
            attributes={"Цвет": "Стандарт"},
            quantity=10,
            price=300,
        )
    )
    await shop_session.flush()

    result = await _accessories_importer(shop_session, city).apply(ACCESSORY_TYPO)

    assert result.created_count == 0
    assert result.updated_count == 0
    assert result.zeroed_count == 0
    assert result.errors == [
        RowError(2, "непонятная цена «триста»"),
        RowError(0, NOTHING_READ),
    ]
    assert await _stock(shop_session) == [
        ("Клюшки", "sticks", "Bauer", "Flylite", 4, 4, 12990),
        ("Клюшки", "sticks", "CCM", "Jetspeed", 3, 3, 15000),
        ("Ленты", "accessories", "Howies", "Белая лента", 10, 10, 300),
        ("Шлемы", "gear", "Bauer", "Hyperlite", 2, 2, 14000),
    ]


async def test_accessories_row_on_gear_sheet_keeps_sticks(shop_session):
    city = await _seed(shop_session)

    result = await _gear_importer(shop_session, city).apply(GEAR_ACCESSORIES)

    assert result.created_count == 0
    assert result.updated_count == 0
    assert result.zeroed_count == 0
    assert result.errors == [
        RowError(2, "категория «Аксессуары» относится к другому разделу"),
        RowError(0, NOTHING_READ),
    ]
    assert await _stock(shop_session) == [
        ("Клюшки", "sticks", "Bauer", "Flylite", 4, 4, 12990),
        ("Клюшки", "sticks", "CCM", "Jetspeed", 3, 3, 15000),
        ("Шлемы", "gear", "Bauer", "Hyperlite", 2, 2, 14000),
    ]
    section = await shop_session.scalar(
        select(Category.section).where(Category.name == "Аксессуары")
    )
    assert section == "accessories"


async def test_category_section_error_skips_row_and_imports_the_rest(shop_session):
    city = await _seed(shop_session)
    await CatalogWriter(shop_session, city).ensure_category("Гамаши", "accessories", ())
    await shop_session.flush()

    result = await _gear_importer(shop_session, city).apply(GEAR_FOREIGN_SECTION)

    assert result.created_count == 1
    assert result.updated_count == 0
    assert result.errors == [
        RowError(2, "категория «Гамаши» относится к разделу «accessories»"),
    ]
    section = await shop_session.scalar(select(Category.section).where(Category.name == "Гамаши"))
    assert section == "accessories"
    saved = await _batch(shop_session, "Tacks")
    assert saved.remaining_quantity == 2
    fly = await _batch(shop_session, "Flylite")
    jet = await _batch(shop_session, "Jetspeed")
    assert fly.remaining_quantity == 4
    assert jet.remaining_quantity == 3


X5_CONFLICT = """\
Фирма,Модель,Хват,Флекс,Загиб,Цвет,Количество,Цена продажи
Bauer,X5,левый,70,P92,чёрный,2,10000
Bauer,X5,левый,70,P92,,1,9000
"""

X5_COLORS = """\
Фирма,Модель,Хват,Флекс,Загиб,Цвет,Количество,Цена продажи
Bauer,X5,левый,70,P92,чёрный,2,10000
Bauer,X5,левый,70,P92,белый,1,9000
"""

X5_SPLIT = """\
Фирма,Модель,Хват,Флекс,Загиб,Цвет,Количество,Цена продажи
Bauer,X5,левый,70,P92,2 чёрный,4,10000
"""

X5_STANDARD = "Bauer X5, Хват левый, Загиб P92, Флекс 70, Цвет Стандарт"


async def test_sticks_sheet_does_not_zero_goalie_batch(shop_session):
    city = await _seed(shop_session)
    await CatalogWriter(shop_session, city).upsert(
        ImportRow(
            category="Вратарские клюшки",
            brand="Bauer",
            model="Supreme",
            attributes={"Хват": "левый", "Цвет": "белый", "Флекс": "26", "Загиб": "P31"},
            quantity=4,
            price=20000,
        )
    )
    await shop_session.flush()

    result = await _importer(shop_session, city).apply(SHEET)

    assert result.zeroed_count == 1
    assert result.errors == []
    assert await _stock(shop_session) == [
        ("Вратарские клюшки", "sticks", "Bauer", "Supreme", 4, 4, 20000),
        ("Клюшки", "sticks", "Bauer", "Flylite", 2, 4, 9900),
        ("Клюшки", "sticks", "CCM", "Jetspeed", 0, 3, 15000),
        ("Клюшки", "sticks", "Warrior", "Alpha", 1, 1, 8000),
        ("Шлемы", "gear", "Bauer", "Hyperlite", 2, 2, 14000),
    ]


async def test_blank_color_rejected_when_model_has_real_color(shop_session):
    city = await _seed(shop_session)

    result = await _importer(shop_session, city).apply(X5_CONFLICT)

    assert result.created_count == 1
    assert result.updated_count == 0
    assert result.zeroed_count == 2
    assert result.errors == [RowError(3, "у модели есть цвета, укажите цвет")]
    assert await _stock(shop_session) == [
        ("Клюшки", "sticks", "Bauer", "Flylite", 0, 4, 12990),
        ("Клюшки", "sticks", "Bauer", "X5", 2, 2, 10000),
        ("Клюшки", "sticks", "CCM", "Jetspeed", 0, 3, 15000),
        ("Шлемы", "gear", "Bauer", "Hyperlite", 2, 2, 14000),
    ]


async def test_rejected_standard_row_is_not_zeroed(shop_session):
    city = await _seed(shop_session)
    await CatalogWriter(shop_session, city).upsert(
        _stick("Bauer", "X5", "левый", "70", "Стандарт", "P92", 6, 8000)
    )
    await shop_session.flush()

    result = await _importer(shop_session, city).apply(X5_CONFLICT)

    assert result.created_count == 1
    assert result.updated_count == 0
    assert result.zeroed_count == 2
    assert result.errors == [
        RowError(3, "у модели есть цвета, укажите цвет"),
        RowError(3, f"{X5_STANDARD}: не изменено: ошибка в строке 3"),
    ]
    assert await _stock(shop_session) == [
        ("Клюшки", "sticks", "Bauer", "Flylite", 0, 4, 12990),
        ("Клюшки", "sticks", "Bauer", "X5", 6, 6, 8000),
        ("Клюшки", "sticks", "Bauer", "X5", 2, 2, 10000),
        ("Клюшки", "sticks", "CCM", "Jetspeed", 0, 3, 15000),
        ("Шлемы", "gear", "Bauer", "Hyperlite", 2, 2, 14000),
    ]


async def test_two_real_colors_of_one_model_import(shop_session):
    city = await _seed(shop_session)

    result = await _importer(shop_session, city).apply(X5_COLORS)

    assert result.created_count == 2
    assert result.updated_count == 0
    assert result.zeroed_count == 2
    assert result.errors == []
    assert await _stock(shop_session) == [
        ("Клюшки", "sticks", "Bauer", "Flylite", 0, 4, 12990),
        ("Клюшки", "sticks", "Bauer", "X5", 2, 2, 10000),
        ("Клюшки", "sticks", "Bauer", "X5", 1, 1, 9000),
        ("Клюшки", "sticks", "CCM", "Jetspeed", 0, 3, 15000),
        ("Шлемы", "gear", "Bauer", "Hyperlite", 2, 2, 14000),
    ]


HELMET_TYPO = """\
Категория,Фирма,Модель,Размер,Количество,Цена продажи
Шлем,Bauer,Re-Akt,M,1,12000
Шлем,CCM,Tacks,L,1,11000
"""

HELMET_KNOWN = """\
Категория,Фирма,Модель,Размер,Количество,Цена продажи
Шлемы,Bauer,Hyperlite,M,2,14000
"""


async def test_helmet_typo_is_new_and_hints_existing_helmets(shop_session):
    city = await _seed(shop_session)

    preview = await _gear_importer(shop_session, city).preview(HELMET_TYPO)

    assert preview.new_categories == ["Шлем"]
    assert preview.typo_hints == [("Шлем", "Шлемы")]


async def test_known_category_has_no_warnings(shop_session):
    city = await _seed(shop_session)

    preview = await _gear_importer(shop_session, city).preview(HELMET_KNOWN)

    assert preview.new_categories == []
    assert preview.typo_hints == []


async def test_color_remainder_rejected_when_same_row_has_real_color(shop_session):
    city = await _seed(shop_session)

    result = await _importer(shop_session, city).apply(X5_SPLIT)

    assert result.created_count == 1
    assert result.updated_count == 0
    assert result.errors == [RowError(2, "у модели есть цвета, укажите цвет")]
    assert await _stock(shop_session) == [
        ("Клюшки", "sticks", "Bauer", "Flylite", 0, 4, 12990),
        ("Клюшки", "sticks", "Bauer", "X5", 2, 2, 10000),
        ("Клюшки", "sticks", "CCM", "Jetspeed", 0, 3, 15000),
        ("Шлемы", "gear", "Bauer", "Hyperlite", 2, 2, 14000),
    ]


TWO_FLY = """\
Фирма,Модель,Хват,Флекс,Загиб,Цвет,Количество,Цена продажи
Bauer,Flylite,левый,70,P92,белый,2,11000
CCM,Jetspeed,правый,85,P28,чёрный,3,15000
"""


async def test_apply_two_batches_of_variant_histories_both_and_revert_restores_them(shop_session):
    city = await _seed(shop_session)
    fly = await _batch(shop_session, "Flylite")
    newer = ShopBatch(
        variant_id=fly.variant_id,
        city_id=fly.city_id,
        sell_price=Decimal(10000),
        quantity_in=5,
        remaining_quantity=5,
    )
    shop_session.add(newer)
    await shop_session.flush()

    result = await _importer(shop_session, city).apply(TWO_FLY, applied_by=11)

    assert result.errors == []
    assert result.changes == [
        f"{FLY}: 5 → 2 шт, 10000 → 11000 ₽",
        f"{FLY}: 4 → 0 шт",
    ]
    history = (await ImportHistoryService(shop_session).list_recent(limit=1))[0]
    assert json.loads(history.snapshot_json)["updated_batches"] == [
        {
            "batch_id": newer.id,
            "old_qty": 5,
            "old_price": 10000,
            "new_qty": 2,
            "new_price": 11000,
        },
        {
            "batch_id": fly.id,
            "old_qty": 4,
            "old_price": 12990,
            "new_qty": 0,
            "new_price": 12990,
        },
    ]
    assert newer.remaining_quantity == 2
    assert int(Decimal(newer.sell_price)) == 11000
    assert fly.remaining_quantity == 0

    reverted = await ImportHistoryService(shop_session).revert_import(history.id)

    assert reverted["restored_batches"] == 2
    assert reverted["deleted_batches"] == 0
    assert newer.remaining_quantity == 5
    assert int(Decimal(newer.sell_price)) == 10000
    assert newer.quantity_in == 5
    assert fly.remaining_quantity == 4
    assert int(Decimal(fly.sell_price)) == 12990
    assert fly.quantity_in == 4
