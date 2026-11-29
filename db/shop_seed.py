import sqlite3
from pathlib import Path

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from decimal import Decimal

from db.shop_models import (
    AttributeValue,
    Brand,
    Category,
    CategoryAttribute,
    ProductModel,
    ShopBatch,
    ShopCity,
    ShopReservation,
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


STICK_BRANDS = {
    "Recharge": "CCM",
    "Vision 2": "CCM",
    "Unleashed": "CCM",
    "Ghost": "CCM",
    "Jet Speed 9": "CCM",
    "Trigger 10": "CCM",
    "Pulse 2": "Bauer",
    "Pulse": "Bauer",
    "Fuse": "Bauer",
    "Flylite": "Bauer",
    "9x4": "True",
}


async def import_demo_sticks(session: AsyncSession, bot_db: Path) -> int:
    """Переносит остатки клюшек из демо-базы. Учебный Recharge перед этим удаляется."""
    sticks = await session.scalar(select(Category).where(Category.name == "Клюшки"))
    if sticks is None:
        return 0
    model_ids = select(ProductModel.id).where(ProductModel.category_id == sticks.id)
    variant_ids = select(Variant.id).where(Variant.model_id.in_(model_ids))
    batch_ids = select(ShopBatch.id).where(ShopBatch.variant_id.in_(variant_ids))
    await session.execute(delete(ShopReservation).where(ShopReservation.batch_id.in_(batch_ids)))
    await session.execute(delete(ShopBatch).where(ShopBatch.variant_id.in_(variant_ids)))
    await session.execute(delete(VariantValue).where(VariantValue.variant_id.in_(variant_ids)))
    await session.execute(delete(Variant).where(Variant.model_id.in_(model_ids)))
    await session.execute(delete(ProductModel).where(ProductModel.category_id == sticks.id))
    await session.flush()

    city = await session.scalar(select(ShopCity).where(ShopCity.name == "Магазин"))
    if city is None:
        city = ShopCity(name="Магазин")
        session.add(city)
        await session.flush()
    attrs = {
        item.name: item
        for item in (
            await session.execute(
                select(CategoryAttribute).where(CategoryAttribute.category_id == sticks.id)
            )
        )
        .scalars()
        .all()
    }
    brands = {name: await _brand(session, name) for name in ("CCM", "Bauer", "True")}
    demo = sqlite3.connect(bot_db)
    demo.row_factory = sqlite3.Row
    rows = demo.execute(
        """
        SELECT mo.name AS model, co.name AS color, co.is_default AS is_default,
               fl.value AS flex, cu.name AS curve, gr.name AS grip,
               b.purchase_price AS price, SUM(b.remaining_quantity) AS qty
        FROM batches b
        JOIN products p ON p.id = b.product_id
        JOIN models mo ON mo.id = p.model_id
        JOIN color_options co ON co.id = p.color_id
        JOIN flex_options fl ON fl.id = p.flex_id
        JOIN curve_options cu ON cu.id = p.curve_id
        JOIN grip_options gr ON gr.id = p.grip_id
        WHERE b.remaining_quantity > 0
        GROUP BY mo.name, co.name, co.is_default, fl.value, cu.name, gr.name, b.purchase_price
        """
    ).fetchall()
    demo.close()

    imported = 0
    for row in rows:
        brand_name = STICK_BRANDS.get(row["model"])
        if brand_name is None or row["qty"] <= 0:
            continue
        model = await _model(session, sticks, brands[brand_name], row["model"])
        grip = await _value(session, attrs["Хват"], row["grip"])
        flex = await _value(session, attrs["Флекс"], str(row["flex"]))
        curve = await _value(session, attrs["Загиб"], row["curve"])
        pairs = [
            (attrs["Хват"].id, grip.id),
            (attrs["Флекс"].id, flex.id),
            (attrs["Загиб"].id, curve.id),
        ]
        if not row["is_default"]:
            color = await _value(session, attrs["Цвет"], row["color"])
            pairs.append((attrs["Цвет"].id, color.id))
        variant = await _variant(session, model, pairs)
        await _batch(session, variant, city, str(row["price"]), int(row["qty"]))
        imported += int(row["qty"])
    return imported
