from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from db.shop_models import (
    AttributeValue,
    Brand,
    Category,
    CategoryAttribute,
    ProductModel,
    ShopBatch,
    ShopCity,
    Variant,
    VariantValue,
)

# Имя категории и поля, которые делят остаток. Значения полей владелец заведёт сам.
CATEGORIES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("Клюшки", ("Хват", "Цвет", "Флекс", "Загиб")),
    ("Перчатки", ("Размер", "Цвет")),
    ("Трусы", ("Размер",)),
    ("Термо", ("Размер",)),
    ("Коньки", ("Размер",)),
    ("Налокотники", ("Размер",)),
    ("Шлемы", ("Размер",)),
    ("Щитки", ("Размер",)),
    ("Нагрудники", ("Размер",)),
    ("Аксессуары", ()),
)


async def seed_shop_categories(session: AsyncSession) -> None:
    """Кладёт десять категорий и их поля, если их ещё нет. Размеры и флексы не придумывает."""
    for position, (name, attributes) in enumerate(CATEGORIES):
        category = await session.scalar(select(Category).where(Category.name == name))
        if category is None:
            category = Category(name=name, position=position)
            session.add(category)
            await session.flush()
        else:
            category.position = position

        existing = set(
            (
                await session.execute(
                    select(CategoryAttribute.name).where(CategoryAttribute.category_id == category.id)
                )
            )
            .scalars()
            .all()
        )
        for attr_position, attr_name in enumerate(attributes):
            if attr_name in existing:
                continue
            session.add(
                CategoryAttribute(
                    category_id=category.id,
                    name=attr_name,
                    position=attr_position,
                )
            )


def variant_signature(pairs: list[tuple[int, int]]) -> str:
    """Собирает подпись комбинации, чтобы одна и та же клюшка не заводилась дважды."""
    return "|".join(f"{attribute_id}:{value_id}" for attribute_id, value_id in sorted(pairs))


async def _brand(session: AsyncSession, name: str) -> Brand:
    brand = await session.scalar(select(Brand).where(Brand.name == name))
    if brand is None:
        brand = Brand(name=name)
        session.add(brand)
        await session.flush()
    return brand


async def _value(session: AsyncSession, attribute: CategoryAttribute, value: str) -> AttributeValue:
    item = await session.scalar(
        select(AttributeValue).where(
            AttributeValue.attribute_id == attribute.id,
            AttributeValue.value == value,
        )
    )
    if item is None:
        item = AttributeValue(attribute_id=attribute.id, value=value)
        session.add(item)
        await session.flush()
    return item


async def _model(
    session: AsyncSession,
    category: Category,
    brand: Brand,
    name: str,
) -> ProductModel:
    model = await session.scalar(
        select(ProductModel).where(
            ProductModel.category_id == category.id,
            ProductModel.brand_id == brand.id,
            ProductModel.name == name,
        )
    )
    if model is None:
        model = ProductModel(category_id=category.id, brand_id=brand.id, name=name)
        session.add(model)
        await session.flush()
    return model


async def _variant(
    session: AsyncSession,
    model: ProductModel,
    pairs: list[tuple[int, int]],
) -> Variant:
    signature = variant_signature(pairs)
    variant = await session.scalar(
        select(Variant).where(Variant.model_id == model.id, Variant.signature == signature)
    )
    if variant is not None:
        return variant
    variant = Variant(model_id=model.id, signature=signature)
    session.add(variant)
    await session.flush()
    for attribute_id, value_id in pairs:
        session.add(
            VariantValue(variant_id=variant.id, attribute_id=attribute_id, value_id=value_id)
        )
    await session.flush()
    return variant


async def _batch(
    session: AsyncSession,
    variant: Variant,
    city: ShopCity,
    price: str,
    quantity: int,
) -> None:
    existing = await session.scalar(
        select(ShopBatch.id).where(
            ShopBatch.variant_id == variant.id,
            ShopBatch.city_id == city.id,
        )
    )
    if existing is not None:
        return
    session.add(
        ShopBatch(
            variant_id=variant.id,
            city_id=city.id,
            sell_price=Decimal(price),
            quantity_in=quantity,
            remaining_quantity=quantity,
        )
    )


async def seed_shop_preview(session: AsyncSession) -> None:
    """Шлем и лента для короткого пути. Клюшки приходят из демо-склада отдельно."""
    city = await session.scalar(select(ShopCity).where(ShopCity.name == "Магазин"))
    if city is None:
        city = ShopCity(name="Магазин")
        session.add(city)
        await session.flush()

    ccm = await _brand(session, "CCM")
    bauer = await _brand(session, "Bauer")

    helmets = await session.scalar(select(Category).where(Category.name == "Шлемы"))
    accessories = await session.scalar(select(Category).where(Category.name == "Аксессуары"))
    if helmets is None or accessories is None:
        return

    size_attr = await session.scalar(
        select(CategoryAttribute).where(
            CategoryAttribute.category_id == helmets.id,
            CategoryAttribute.name == "Размер",
        )
    )
    if size_attr is not None:
        size_m = await _value(session, size_attr, "M")
        await _value(session, size_attr, "L")
        helmet = await _model(session, helmets, bauer, "Hyperlite")
        variant = await _variant(session, helmet, [(size_attr.id, size_m.id)])
        await _batch(session, variant, city, "14000", 3)

    tape = await _model(session, accessories, ccm, "Лента")
    variant = await _variant(session, tape, [])
    await _batch(session, variant, city, "500", 10)
