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
    CategoryProtectedError,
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
            CategoryAttribute.name == "Размер",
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

    await admin.delete_category(empty_id)
    await admin.delete_category(stocked_id)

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


async def test_delete_category_raises_when_reserved(shop_session):
    """Отменённая бронь тоже держит партию: категорию не удаляем."""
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

    with pytest.raises(CategoryInUseError, match="Скрой") as caught:
        await admin.delete_category(category.id)

    assert caught.value.category_id == category.id
    assert await _present(shop_session, Category, category.id)
    assert await _present(shop_session, ProductModel, model.id)
    assert await _present(shop_session, Variant, variant.id)
    assert await _present(shop_session, AttributeValue, value_id)
    assert await _present(shop_session, ShopBatch, batch.id)
    assert await _present(shop_session, ShopReservation, reservation.id)
    hidden = await shop_session.scalar(
        select(Category.is_hidden).where(Category.id == category.id)
    )
    assert hidden is False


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
    )


async def test_sold_reservation_blocks_delete(shop_session):
    """Проданная бронь — история: удалить нельзя, в причине число броней."""
    category = await _category(shop_session, "Щитки")
    _brand, model, _variant, batch, _value_id = await _linked(shop_session, category)
    model.photo_file_id = "AgAC_pads"
    customer = Customer(telegram_id=501, name="Иван")
    shop_session.add(customer)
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
        can_delete=False,
        delete_block="есть история броней: 1 — только скрыть",
    )


async def test_system_category_cannot_delete(shop_session):
    """«Клюшки» системные: карточка без удаления, delete_category не стирает строку."""
    category = await _category(shop_session, "Клюшки")
    admin = CatalogAdmin(shop_session)
    card = await admin.category_card(category.id)
    assert card is not None
    assert card.is_system is True
    assert card.can_delete is False
    assert card.delete_block == "системная — только скрыть"
    with pytest.raises(CategoryProtectedError, match="системная") as caught:
        await admin.delete_category(category.id)
    assert caught.value.category_id == category.id
    assert await _present(shop_session, Category, category.id)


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
