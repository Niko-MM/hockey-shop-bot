"""Кабинет каталога: удаление категории, скрытие, фото модели и обнуление остатков."""

from decimal import Decimal

import pytest
from sqlalchemy import func, select

from db.shop_models import (
    AttributeValue,
    Brand,
    Category,
    CategoryAttribute,
    Customer,
    ModelColorPhoto,
    ModelPhoto,
    ProductModel,
    ReservationStatus,
    ShopBatch,
    ShopCity,
    ShopReservation,
    Variant,
    VariantValue,
)
from repositories.catalog_admin import (
    CatalogAdmin,
    CategoryCard,
    CategoryInUseError,
    CategoryView,
    ColorView,
    ModelView,
)

pytestmark = pytest.mark.asyncio


async def _category(session, name: str) -> Category:
    category = await session.scalar(select(Category).where(Category.name == name))
    assert category is not None
    return category


async def _present(session, model, row_id: int) -> bool:
    found = await session.scalar(select(model.id).where(model.id == row_id))
    return found is not None


async def _linked(
    session,
    category: Category,
    *,
    remaining: int = 4,
    attribute_name: str = "Размер",
) -> tuple[Brand, ProductModel, Variant, ShopBatch, int]:
    """Модель, вариант, значение поля и партия. Бронь не создаёт."""
    brand = Brand(name="Bauer")
    city = ShopCity(name="Казань")
    session.add_all([brand, city])
    await session.flush()
    model = ProductModel(category_id=category.id, brand_id=brand.id, name="Flylite")
    session.add(model)
    await session.flush()
    variant = Variant(model_id=model.id, signature="m")
    session.add(variant)
    await session.flush()
    attribute = await session.scalar(
        select(CategoryAttribute).where(
            CategoryAttribute.category_id == category.id,
            CategoryAttribute.name == attribute_name,
        )
    )
    assert attribute is not None
    value = AttributeValue(attribute_id=attribute.id, value="M")
    session.add(value)
    await session.flush()
    session.add(
        VariantValue(variant_id=variant.id, attribute_id=attribute.id, value_id=value.id)
    )
    batch = ShopBatch(
        variant_id=variant.id,
        city_id=city.id,
        sell_price=Decimal("15000.00"),
        quantity_in=remaining,
        remaining_quantity=remaining,
    )
    session.add(batch)
    await session.flush()
    return brand, model, variant, batch, value.id


def _reserve(
    batch: ShopBatch,
    customer: Customer,
    status: ReservationStatus,
    *,
    quantity: int = 1,
) -> ShopReservation:
    return ShopReservation(
        batch_id=batch.id,
        customer_id=customer.id,
        quantity=quantity,
        unit_price=Decimal(batch.sell_price),
        status=status,
    )


async def _remaining(session, batch_id: int) -> int:
    remaining = await session.scalar(
        select(ShopBatch.remaining_quantity).where(ShopBatch.id == batch_id)
    )
    assert remaining is not None
    return int(remaining)


async def _other_batch(
    session,
    category: Category,
    city_id: int,
    *,
    remaining: int = 7,
) -> ShopBatch:
    """Партия другой категории в том же городе. По ней видно, что чужой остаток не меняется."""
    brand = Brand(name="CCM")
    session.add(brand)
    await session.flush()
    model = ProductModel(category_id=category.id, brand_id=brand.id, name="Tacks")
    session.add(model)
    await session.flush()
    variant = Variant(model_id=model.id, signature="o")
    session.add(variant)
    await session.flush()
    batch = ShopBatch(
        variant_id=variant.id,
        city_id=city_id,
        sell_price=Decimal("9000.00"),
        quantity_in=remaining,
        remaining_quantity=remaining,
    )
    session.add(batch)
    await session.flush()
    return batch


async def _sticks_with_other(session):
    """«Клюшки» с партией и партия «Нагрудников» в том же городе."""
    sticks = await _category(session, "Клюшки")
    other = await _category(session, "Нагрудники")
    _brand, _model, _variant, batch, _value_id = await _linked(
        session,
        sticks,
        attribute_name="Флекс",
    )
    other_batch = await _other_batch(session, other, batch.city_id)
    return sticks, batch, other_batch


async def _view(admin: CatalogAdmin, category_id: int) -> CategoryView:
    rows = await admin.categories()
    return next(row for row in rows if row.id == category_id)


async def test_delete_empty_category(shop_session):
    """Пустая категория удаляется. Без броней уходят и модели с партиями."""
    empty = await _category(shop_session, "Коньки")
    stocked = await _category(shop_session, "Нагрудники")
    brand, model, variant, batch, value_id = await _linked(shop_session, stocked)
    link_id = await shop_session.scalar(
        select(VariantValue.id).where(VariantValue.variant_id == variant.id)
    )
    assert link_id is not None
    empty_id = empty.id
    stocked_id = stocked.id
    brand_id = brand.id
    model_id = model.id
    variant_id = variant.id
    batch_id = batch.id
    admin = CatalogAdmin(shop_session)

    assert await admin.delete_category(empty_id) == "deleted"
    assert await admin.delete_category(stocked_id) == "deleted"

    assert not await _present(shop_session, Category, empty_id)
    assert not await _present(shop_session, Category, stocked_id)
    assert not await _present(shop_session, ProductModel, model_id)
    assert not await _present(shop_session, Variant, variant_id)
    assert not await _present(shop_session, VariantValue, link_id)
    assert not await _present(shop_session, AttributeValue, value_id)
    assert not await _present(shop_session, ShopBatch, batch_id)
    assert await _present(shop_session, Brand, brand_id)
    for category_id in (empty_id, stocked_id):
        left = await shop_session.scalar(
            select(func.count())
            .select_from(CategoryAttribute)
            .where(CategoryAttribute.category_id == category_id)
        )
        assert int(left or 0) == 0
    sticks = await _category(shop_session, "Клюшки")
    stick_fields = await shop_session.scalar(
        select(func.count())
        .select_from(CategoryAttribute)
        .where(CategoryAttribute.category_id == sticks.id)
    )
    assert int(stick_fields or 0) == 4


async def test_cancelled_reservation_archives(shop_session):
    """Отменённая бронь — история: категорию архивируем, строку и бронь оставляем."""
    category = await _category(shop_session, "Щитки")
    _brand, model, variant, batch, value_id = await _linked(shop_session, category)
    customer = Customer(telegram_id=501, name="Иван")
    shop_session.add(customer)
    await shop_session.flush()
    reservation = _reserve(batch, customer, ReservationStatus.CANCELLED)
    shop_session.add(reservation)
    await shop_session.flush()
    admin = CatalogAdmin(shop_session)
    assert await _view(admin, category.id) == CategoryView(
        id=category.id,
        name="Щитки",
        section="gear",
        is_hidden=False,
        is_system=False,
        model_count=1,
        free_count=4,
        held_count=0,
    )

    assert await admin.delete_category(category.id) == "archived"

    stored = await shop_session.get(Category, category.id)
    assert stored is not None
    assert stored.is_hidden is True
    assert stored.archived_at is not None
    assert await _present(shop_session, ProductModel, model.id)
    assert await _present(shop_session, Variant, variant.id)
    assert await _present(shop_session, AttributeValue, value_id)
    assert await _present(shop_session, ShopBatch, batch.id)
    assert await _present(shop_session, ShopReservation, reservation.id)
    assert await _remaining(shop_session, batch.id) == 0
    assert await admin.category_card(category.id) is None
    assert all(row.id != category.id for row in await admin.categories())


async def test_set_hidden_keeps_products(shop_session):
    category = await _category(shop_session, "Термо")
    _brand, model, _variant, batch, _value_id = await _linked(
        shop_session,
        category,
        remaining=5,
    )
    customer = Customer(telegram_id=501, name="Иван")
    shop_session.add(customer)
    await shop_session.flush()
    reservation = _reserve(batch, customer, ReservationStatus.WAITING, quantity=2)
    shop_session.add(reservation)
    await shop_session.flush()
    admin = CatalogAdmin(shop_session)
    shown = CategoryView(
        id=category.id,
        name="Термо",
        section="gear",
        is_hidden=False,
        is_system=False,
        model_count=1,
        free_count=3,
        held_count=2,
    )
    assert await _view(admin, category.id) == shown

    await admin.set_hidden(category.id, True)

    assert await _view(admin, category.id) == CategoryView(
        id=category.id,
        name="Термо",
        section="gear",
        is_hidden=True,
        is_system=False,
        model_count=1,
        free_count=3,
        held_count=2,
    )
    assert await _present(shop_session, ProductModel, model.id)
    assert await _present(shop_session, ShopBatch, batch.id)
    assert await _present(shop_session, ShopReservation, reservation.id)
    remaining = await shop_session.scalar(
        select(ShopBatch.remaining_quantity).where(ShopBatch.id == batch.id)
    )
    assert remaining == 5
    assert len(await admin.categories()) == 11

    await admin.set_hidden(category.id, False)

    assert await _view(admin, category.id) == shown


async def test_set_and_clear_photo(shop_session):
    category = await _category(shop_session, "Шлемы")
    brand = Brand(name="Bauer")
    shop_session.add(brand)
    await shop_session.flush()
    model = ProductModel(category_id=category.id, brand_id=brand.id, name="Flylite")
    shop_session.add(model)
    await shop_session.flush()
    admin = CatalogAdmin(shop_session)
    bare = ModelView(
        id=model.id,
        brand_name="Bauer",
        name="Flylite",
        has_photo=False,
        colors_total=0,
        colors_with_photo=0,
    )
    assert await admin.models(category.id) == [bare]

    await admin.set_photo(model.id, "AgAC_flylite")

    saved = await shop_session.scalar(
        select(ProductModel.photo_file_id).where(ProductModel.id == model.id)
    )
    assert saved == "AgAC_flylite"
    assert await admin.models(category.id) == [
        ModelView(
            id=model.id,
            brand_name="Bauer",
            name="Flylite",
            has_photo=True,
            colors_total=0,
            colors_with_photo=0,
        )
    ]

    await admin.clear_photo(model.id)

    saved = await shop_session.scalar(
        select(ProductModel.photo_file_id).where(ProductModel.id == model.id)
    )
    assert saved is None
    assert await admin.models(category.id) == [bare]


async def test_empty_category_can_delete(shop_session):
    """Пустая несистемная категория удаляется."""
    category = await _category(shop_session, "Коньки")
    card = await CatalogAdmin(shop_session).category_card(category.id)
    assert card == CategoryCard(
        id=category.id,
        name="Коньки",
        section="gear",
        is_hidden=False,
        is_system=False,
        model_count=0,
        models_with_photo=0,
        variant_count=0,
        free_count=0,
        held_count=0,
        reservation_count=0,
        sold_count=0,
        can_delete=True,
        delete_block=None,
        will_archive=False,
    )


async def test_sold_reservation_will_archive(shop_session):
    """Проданная бронь не держит штуки: удалить можно, категория уйдёт в архив."""
    category = await _category(shop_session, "Щитки")
    _brand, model, _variant, batch, _value_id = await _linked(shop_session, category)
    customer = Customer(telegram_id=501, name="Иван")
    shop_session.add(customer)
    shop_session.add(
        ModelPhoto(model_id=model.id, value_id=None, file_id="AgAC_pads", position=0)
    )
    await shop_session.flush()
    shop_session.add(_reserve(batch, customer, ReservationStatus.SOLD))
    await shop_session.flush()
    card = await CatalogAdmin(shop_session).category_card(category.id)
    assert card == CategoryCard(
        id=category.id,
        name="Щитки",
        section="gear",
        is_hidden=False,
        is_system=False,
        model_count=1,
        models_with_photo=1,
        variant_count=1,
        free_count=4,
        held_count=0,
        reservation_count=1,
        sold_count=1,
        can_delete=True,
        delete_block=None,
        will_archive=True,
    )


async def test_delete_sticks_without_reservations(shop_session):
    """«Клюшки» без броней стираются. Партия другой категории остаётся."""
    sticks, batch, other_batch = await _sticks_with_other(shop_session)
    admin = CatalogAdmin(shop_session)
    card = await admin.category_card(sticks.id)
    assert card is not None
    assert card.is_system is True
    assert card.can_delete is True
    assert card.delete_block is None
    assert card.will_archive is False

    assert await admin.delete_category(sticks.id) == "deleted"

    assert not await _present(shop_session, Category, sticks.id)
    assert not await _present(shop_session, ShopBatch, batch.id)
    assert await _remaining(shop_session, other_batch.id) == 7


async def test_delete_sticks_with_sold_archives(shop_session):
    """Проданная бронь на «Клюшках» уводит категорию в архив и обнуляет только её партии."""
    sticks, batch, other_batch = await _sticks_with_other(shop_session)
    customer = Customer(telegram_id=501, name="Иван")
    shop_session.add(customer)
    await shop_session.flush()
    reservation = _reserve(batch, customer, ReservationStatus.SOLD)
    shop_session.add(reservation)
    await shop_session.flush()
    admin = CatalogAdmin(shop_session)

    assert await admin.delete_category(sticks.id) == "archived"

    stored = await shop_session.get(Category, sticks.id)
    assert stored is not None
    assert stored.is_hidden is True
    assert stored.archived_at is not None
    assert await _present(shop_session, ShopBatch, batch.id)
    assert await _present(shop_session, ShopReservation, reservation.id)
    assert await _remaining(shop_session, batch.id) == 0
    assert await _remaining(shop_session, other_batch.id) == 7
    assert await admin.category_card(sticks.id) is None
    assert "Клюшки" not in [row.name for row in await admin.categories()]


async def test_delete_sticks_with_waiting_raises(shop_session):
    """Живая бронь на «Клюшках» запрещает удаление. Чужой остаток не меняется."""
    sticks, batch, other_batch = await _sticks_with_other(shop_session)
    customer = Customer(telegram_id=501, name="Иван")
    shop_session.add(customer)
    await shop_session.flush()
    reservation = _reserve(batch, customer, ReservationStatus.WAITING)
    shop_session.add(reservation)
    await shop_session.flush()
    admin = CatalogAdmin(shop_session)
    card = await admin.category_card(sticks.id)
    assert card is not None
    assert card.can_delete is False
    assert card.delete_block == "есть живые брони: 1"
    assert card.will_archive is True

    with pytest.raises(CategoryInUseError, match="есть живые брони: 1 — закрой их") as caught:
        await admin.delete_category(sticks.id)

    assert caught.value.category_id == sticks.id
    stored = await shop_session.get(Category, sticks.id)
    assert stored is not None
    assert stored.is_hidden is False
    assert stored.archived_at is None
    assert await _present(shop_session, ShopReservation, reservation.id)
    assert await _remaining(shop_session, batch.id) == 4
    assert await _remaining(shop_session, other_batch.id) == 7


async def test_delete_category_with_color_photo(shop_session):
    """Фото цвета снимается до моделей и значений, IntegrityError нет."""
    category = await _category(shop_session, "Нагрудники")
    _brand, model, _variant, _batch, value_id = await _linked(shop_session, category)
    photo = ModelColorPhoto(model_id=model.id, value_id=value_id, file_id="AgAC_black")
    shop_session.add(photo)
    await shop_session.flush()
    photo_id = photo.id
    category_id = category.id
    await CatalogAdmin(shop_session).delete_category(category_id)
    assert not await _present(shop_session, ModelColorPhoto, photo_id)
    assert not await _present(shop_session, Category, category_id)
    assert not await _present(shop_session, ProductModel, model.id)
    assert not await _present(shop_session, AttributeValue, value_id)


async def test_color_photos(shop_session):
    """Два цвета — две строки. Повторный set не плодит фото, clear снимает."""
    category = await _category(shop_session, "Перчатки")
    brand = Brand(name="Bauer")
    shop_session.add(brand)
    await shop_session.flush()
    model = ProductModel(category_id=category.id, brand_id=brand.id, name="Tacks")
    shop_session.add(model)
    await shop_session.flush()
    color_attr = await shop_session.scalar(
        select(CategoryAttribute).where(
            CategoryAttribute.category_id == category.id,
            CategoryAttribute.name == "Цвет",
        )
    )
    assert color_attr is not None
    black = AttributeValue(attribute_id=color_attr.id, value="чёрный")
    white = AttributeValue(attribute_id=color_attr.id, value="белый")
    unused = AttributeValue(attribute_id=color_attr.id, value="синий")
    shop_session.add_all([black, white, unused])
    await shop_session.flush()
    for signature, value in (("black-a", black), ("black-b", black), ("white", white)):
        variant = Variant(model_id=model.id, signature=signature)
        shop_session.add(variant)
        await shop_session.flush()
        shop_session.add(
            VariantValue(
                variant_id=variant.id,
                attribute_id=color_attr.id,
                value_id=value.id,
            )
        )
    await shop_session.flush()
    admin = CatalogAdmin(shop_session)
    bare = [
        ColorView(value_id=white.id, value="белый", has_photo=False),
        ColorView(value_id=black.id, value="чёрный", has_photo=False),
    ]
    assert await admin.colors(model.id) == bare
    assert await admin.models(category.id) == [
        ModelView(
            id=model.id,
            brand_name="Bauer",
            name="Tacks",
            has_photo=False,
            colors_total=2,
            colors_with_photo=0,
        )
    ]

    await admin.set_color_photo(model.id, black.id, "AgAC_black")

    assert await admin.colors(model.id) == [
        ColorView(value_id=white.id, value="белый", has_photo=False),
        ColorView(value_id=black.id, value="чёрный", has_photo=True),
    ]

    await admin.set_color_photo(model.id, black.id, "AgAC_black_2")

    photos = (
        await shop_session.scalars(
            select(ModelColorPhoto).where(ModelColorPhoto.model_id == model.id)
        )
    ).all()
    assert len(photos) == 1
    assert photos[0].value_id == black.id
    assert photos[0].file_id == "AgAC_black_2"
    listed = await admin.models(category.id)
    assert listed[0].colors_total == 2
    assert listed[0].colors_with_photo == 1

    await admin.clear_color_photo(model.id, black.id)

    assert await admin.colors(model.id) == bare
    left = await shop_session.scalar(
        select(func.count())
        .select_from(ModelColorPhoto)
        .where(ModelColorPhoto.model_id == model.id)
    )
    assert int(left or 0) == 0
    listed = await admin.models(category.id)
    assert listed[0].colors_with_photo == 0


async def test_add_photo_stops_at_ten(shop_session):
    """Десять снимков идут по порядку добавления. Одиннадцатый не пишется."""
    category = await _category(shop_session, "Шлемы")
    brand = Brand(name="Bauer")
    shop_session.add(brand)
    await shop_session.flush()
    model = ProductModel(category_id=category.id, brand_id=brand.id, name="Flylite")
    shop_session.add(model)
    await shop_session.flush()
    admin = CatalogAdmin(shop_session)
    file_ids = [f"AgAC_{index}" for index in range(10)]

    for index, file_id in enumerate(file_ids, start=1):
        assert await admin.add_photo(model.id, 0, file_id) == index

    assert await admin.photos(model.id) == file_ids
    assert await admin.add_photo(model.id, 0, "AgAC_extra") == 10
    assert await admin.photos(model.id) == file_ids
    positions = (
        await shop_session.scalars(
            select(ModelPhoto.position)
            .where(ModelPhoto.model_id == model.id, ModelPhoto.value_id.is_(None))
            .order_by(ModelPhoto.position, ModelPhoto.id)
        )
    ).all()
    assert list(positions) == list(range(10))
    mirror = await shop_session.scalar(
        select(ProductModel.photo_file_id).where(ProductModel.id == model.id)
    )
    assert mirror == "AgAC_0"
    stored = await shop_session.scalar(
        select(func.count()).select_from(ModelPhoto).where(ModelPhoto.model_id == model.id)
    )
    assert int(stored or 0) == 10


async def test_clear_photos_keeps_other_slot(shop_session):
    """Очистка цвета не трогает общие фото, очистка общих не трогает цвет."""
    category = await _category(shop_session, "Перчатки")
    brand = Brand(name="Bauer")
    shop_session.add(brand)
    await shop_session.flush()
    model = ProductModel(category_id=category.id, brand_id=brand.id, name="Tacks")
    shop_session.add(model)
    await shop_session.flush()
    color_attr = await shop_session.scalar(
        select(CategoryAttribute).where(
            CategoryAttribute.category_id == category.id,
            CategoryAttribute.name == "Цвет",
        )
    )
    assert color_attr is not None
    black = AttributeValue(attribute_id=color_attr.id, value="чёрный")
    shop_session.add(black)
    await shop_session.flush()
    admin = CatalogAdmin(shop_session)
    assert await admin.add_photo(model.id, 0, "general-1") == 1
    assert await admin.add_photo(model.id, 0, "general-2") == 2
    assert await admin.add_photo(model.id, black.id, "black-1") == 1

    await admin.clear_photos(model.id, black.id)

    assert await admin.photos(model.id) == ["general-1", "general-2"]
    assert await admin.photos(model.id, black.id) == []
    mirror = await shop_session.scalar(
        select(ProductModel.photo_file_id).where(ProductModel.id == model.id)
    )
    assert mirror == "general-1"
    color_left = await shop_session.scalar(
        select(func.count())
        .select_from(ModelColorPhoto)
        .where(ModelColorPhoto.model_id == model.id)
    )
    assert int(color_left or 0) == 0

    assert await admin.add_photo(model.id, black.id, "black-2") == 1
    await admin.clear_photos(model.id)

    assert await admin.photos(model.id) == []
    assert await admin.photos(model.id, black.id) == ["black-2"]
    mirror = await shop_session.scalar(
        select(ProductModel.photo_file_id).where(ProductModel.id == model.id)
    )
    assert mirror is None
    color_file = await shop_session.scalar(
        select(ModelColorPhoto.file_id).where(ModelColorPhoto.model_id == model.id)
    )
    assert color_file == "black-2"


async def test_photo_flags_follow_model_photos(shop_session):
    """has_photo, colors_with_photo и models_with_photo считаются по model_photos."""
    category = await _category(shop_session, "Налокотники")
    brand = Brand(name="Bauer")
    shop_session.add(brand)
    await shop_session.flush()
    model = ProductModel(category_id=category.id, brand_id=brand.id, name="Tacks")
    model.photo_file_id = "stale-model"
    shop_session.add(model)
    await shop_session.flush()
    color_attr = await shop_session.scalar(
        select(CategoryAttribute).where(
            CategoryAttribute.category_id == category.id,
            CategoryAttribute.name == "Цвет",
        )
    )
    assert color_attr is not None
    black = AttributeValue(attribute_id=color_attr.id, value="чёрный")
    shop_session.add(black)
    await shop_session.flush()
    variant = Variant(model_id=model.id, signature="black")
    shop_session.add(variant)
    await shop_session.flush()
    shop_session.add(
        VariantValue(
            variant_id=variant.id,
            attribute_id=color_attr.id,
            value_id=black.id,
        )
    )
    shop_session.add(
        ModelColorPhoto(model_id=model.id, value_id=black.id, file_id="stale-color")
    )
    await shop_session.flush()
    admin = CatalogAdmin(shop_session)
    listed = (await admin.models(category.id))[0]
    assert listed.has_photo is False
    assert listed.colors_total == 1
    assert listed.colors_with_photo == 0
    assert await admin.colors(model.id) == [
        ColorView(value_id=black.id, value="чёрный", has_photo=False),
    ]
    card = await admin.category_card(category.id)
    assert card is not None
    assert card.models_with_photo == 0

    shop_session.add_all(
        [
            ModelPhoto(model_id=model.id, value_id=None, file_id="general", position=0),
            ModelPhoto(model_id=model.id, value_id=black.id, file_id="black", position=0),
        ]
    )
    await shop_session.flush()

    listed = (await admin.models(category.id))[0]
    assert listed.has_photo is True
    assert listed.colors_with_photo == 1
    assert await admin.colors(model.id) == [
        ColorView(value_id=black.id, value="чёрный", has_photo=True),
    ]
    card = await admin.category_card(category.id)
    assert card is not None
    assert card.models_with_photo == 1


async def test_delete_category_removes_model_photos(shop_session):
    """Удаление категории снимает строки model_photos общего фото и цвета."""
    category = await _category(shop_session, "Нагрудники")
    _brand, model, _variant, _batch, value_id = await _linked(shop_session, category)
    admin = CatalogAdmin(shop_session)
    await admin.add_photo(model.id, 0, "general")
    await admin.add_photo(model.id, value_id, "color")
    general_id = await shop_session.scalar(
        select(ModelPhoto.id).where(
            ModelPhoto.model_id == model.id,
            ModelPhoto.value_id.is_(None),
        )
    )
    color_id = await shop_session.scalar(
        select(ModelPhoto.id).where(
            ModelPhoto.model_id == model.id,
            ModelPhoto.value_id == value_id,
        )
    )
    color_mirror = await shop_session.scalar(
        select(ModelColorPhoto.id).where(ModelColorPhoto.model_id == model.id)
    )
    assert general_id is not None
    assert color_id is not None
    assert color_mirror is not None
    category_id = category.id

    await admin.delete_category(category_id)

    assert not await _present(shop_session, ModelPhoto, general_id)
    assert not await _present(shop_session, ModelPhoto, color_id)
    assert not await _present(shop_session, ModelColorPhoto, color_mirror)
    assert not await _present(shop_session, Category, category_id)
    assert not await _present(shop_session, ProductModel, model.id)


async def test_reset_stock(shop_session):
    """Свободные штуки снимаются. Waiting остаётся, sold и cancelled не держат остаток.

    Чужая категория не меняется. Повторный вызов возвращает 0.
    """
    category = await _category(shop_session, "Щитки")
    other = await _category(shop_session, "Нагрудники")
    _brand, _model, variant, held_batch, _value_id = await _linked(
        shop_session,
        category,
        remaining=5,
    )
    plain_batch = ShopBatch(
        variant_id=variant.id,
        city_id=held_batch.city_id,
        sell_price=Decimal("15000.00"),
        quantity_in=4,
        remaining_quantity=4,
    )
    closed_batch = ShopBatch(
        variant_id=variant.id,
        city_id=held_batch.city_id,
        sell_price=Decimal("15000.00"),
        quantity_in=6,
        remaining_quantity=6,
    )
    shop_session.add_all([plain_batch, closed_batch])
    await shop_session.flush()
    other_brand = Brand(name="CCM")
    shop_session.add(other_brand)
    await shop_session.flush()
    other_model = ProductModel(category_id=other.id, brand_id=other_brand.id, name="Tacks")
    shop_session.add(other_model)
    await shop_session.flush()
    other_variant = Variant(model_id=other_model.id, signature="o")
    shop_session.add(other_variant)
    await shop_session.flush()
    other_batch = ShopBatch(
        variant_id=other_variant.id,
        city_id=held_batch.city_id,
        sell_price=Decimal("9000.00"),
        quantity_in=7,
        remaining_quantity=7,
    )
    shop_session.add(other_batch)
    await shop_session.flush()
    customer = Customer(telegram_id=501, name="Иван")
    shop_session.add(customer)
    await shop_session.flush()
    shop_session.add_all(
        [
            _reserve(held_batch, customer, ReservationStatus.WAITING, quantity=2),
            _reserve(held_batch, customer, ReservationStatus.SOLD, quantity=1),
            _reserve(closed_batch, customer, ReservationStatus.CANCELLED, quantity=2),
            _reserve(other_batch, customer, ReservationStatus.WAITING, quantity=1),
        ]
    )
    await shop_session.flush()
    admin = CatalogAdmin(shop_session)

    # 5−2 waiting, партия без броней, sold/cancelled не вычитаются.
    assert await admin.reset_stock(category.id) == 3 + 4 + 6

    assert await _remaining(shop_session, held_batch.id) == 2
    assert await _remaining(shop_session, plain_batch.id) == 0
    assert await _remaining(shop_session, closed_batch.id) == 0
    assert await _remaining(shop_session, other_batch.id) == 7
    card = await admin.category_card(category.id)
    assert card is not None
    assert card.free_count == 0
    assert card.held_count == 2

    assert await admin.reset_stock(category.id) == 0
    assert await _remaining(shop_session, held_batch.id) == 2
    assert await _remaining(shop_session, other_batch.id) == 7
