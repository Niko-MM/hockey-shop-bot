"""Разделы: у шлема и аксессуаров поля категории, у клюшек фиксированный порядок полей."""

import pytest
from sqlalchemy import select

from db.shop_models import Category, CategoryAttribute
from services.catalog.sections import (
    FieldSpec,
    accessories_spec,
    gear_spec,
    section_spec,
    sticks_spec,
)
from services.catalog.steps import AttributeStep, QtyStep


async def _attributes(session, name: str) -> list[CategoryAttribute]:
    category = await session.scalar(select(Category).where(Category.name == name))
    assert category is not None
    rows = await session.scalars(
        select(CategoryAttribute)
        .where(CategoryAttribute.category_id == category.id)
        .order_by(CategoryAttribute.position, CategoryAttribute.id)
    )
    return list(rows)


@pytest.mark.asyncio
async def test_helmet_steps_are_category_brand_model_size_qty(shop_session):
    """Шлем: категория, фирма, модель, «Размер» и «Цвет» из сида, одна штука."""
    attributes = await _attributes(shop_session, "Шлемы")
    spec = gear_spec(attributes)
    by_name = {attr.name: attr for attr in attributes}

    assert spec.section == "gear"
    assert spec.title == "Форма"
    assert spec.max_qty == 1
    assert [step.key for step in spec.steps] == [
        "category",
        "brand",
        "model",
        f"attr:{by_name['Размер'].id}",
        f"attr:{by_name['Цвет'].id}",
        "qty",
    ]
    size = spec.steps[3]
    assert isinstance(size, AttributeStep)
    assert size.attr_name == "Размер"
    color = spec.steps[4]
    assert isinstance(color, AttributeStep)
    assert color.attr_name == "Цвет"
    qty = spec.steps[-1]
    assert isinstance(qty, QtyStep)
    assert qty.max_qty == 1
    assert [(field.attr_id, field.name) for field in spec.fields] == [
        (by_name["Размер"].id, "Размер"),
        (by_name["Цвет"].id, "Цвет"),
    ]
    assert all(isinstance(field, FieldSpec) for field in spec.fields)
    assert [step.key for step in spec.nav_steps] == ["category", "brand", "model"]


@pytest.mark.asyncio
async def test_gear_fields_follow_category_position(shop_session):
    """Поля формы не зашиты: порядок — position, новое поле категории попадает в шаги."""
    gloves = await shop_session.scalar(select(Category).where(Category.name == "Перчатки"))
    assert gloves is not None
    attributes = await _attributes(shop_session, "Перчатки")
    by_name = {attr.name: attr for attr in attributes}
    by_name["Цвет"].position = 0
    by_name["Размер"].position = 1
    shop_session.add(
        CategoryAttribute(category_id=gloves.id, name="Жёсткость", position=2)
    )
    await shop_session.flush()

    loaded = await _attributes(shop_session, "Перчатки")
    spec = gear_spec(loaded)
    fresh = {attr.name: attr for attr in loaded}
    names = [step.attr_name for step in spec.steps if isinstance(step, AttributeStep)]

    assert names == ["Цвет", "Размер", "Жёсткость"]
    assert [(field.attr_id, field.name) for field in spec.fields] == [
        (fresh["Цвет"].id, "Цвет"),
        (fresh["Размер"].id, "Размер"),
        (fresh["Жёсткость"].id, "Жёсткость"),
    ]
    assert [step.key for step in spec.nav_steps] == ["category", "brand", "model"]


@pytest.mark.asyncio
async def test_sticks_keep_fixed_attribute_order(shop_session):
    """Хват → загиб → флекс → цвет, даже если position в базе другой. Лишнее поле не спрашиваем."""
    sticks = await shop_session.scalar(select(Category).where(Category.name == "Клюшки"))
    assert sticks is not None
    attributes = await _attributes(shop_session, "Клюшки")
    for index, attr in enumerate(reversed(attributes)):
        attr.position = index
    shop_session.add(CategoryAttribute(category_id=sticks.id, name="Лишнее", position=50))
    await shop_session.flush()

    loaded = await _attributes(shop_session, "Клюшки")
    spec = sticks_spec(loaded)
    by_name = {attr.name: attr for attr in loaded}
    names = [step.attr_name for step in spec.steps if isinstance(step, AttributeStep)]

    assert spec.section == "sticks"
    assert spec.title == "Клюшки"
    assert spec.max_qty == 3
    assert [step.key for step in spec.steps[:3]] == ["category", "brand", "model"]
    assert names == ["Хват", "Загиб", "Флекс", "Цвет"]
    assert [(field.attr_id, field.name) for field in spec.fields] == [
        (by_name["Хват"].id, "Хват"),
        (by_name["Загиб"].id, "Загиб"),
        (by_name["Флекс"].id, "Флекс"),
        (by_name["Цвет"].id, "Цвет"),
    ]
    assert [step.key for step in spec.nav_steps] == ["category", "brand", "model"]
    assert spec.steps[-1].key == "qty"
    assert isinstance(spec.steps[-1], QtyStep)
    assert spec.steps[-1].max_qty == 3


@pytest.mark.asyncio
async def test_accessories_steps_are_category_brand_model_color_qty(shop_session):
    """Аксессуары: категория, фирма, модель, «Цвет», количество до 5."""
    category = await shop_session.scalar(select(Category).where(Category.name == "Аксессуары"))
    assert category is not None
    shop_session.add(CategoryAttribute(category_id=category.id, name="Цвет", position=0))
    await shop_session.flush()

    attributes = await _attributes(shop_session, "Аксессуары")
    spec = accessories_spec(attributes)

    assert spec.section == "accessories"
    assert spec.title == "Аксессуары"
    assert spec.max_qty == 5
    assert [step.key for step in spec.steps] == [
        "category",
        "brand",
        "model",
        f"attr:{attributes[0].id}",
        "qty",
    ]
    color = spec.steps[3]
    assert isinstance(color, AttributeStep)
    assert color.attr_name == "Цвет"
    qty = spec.steps[-1]
    assert isinstance(qty, QtyStep)
    assert qty.max_qty == 5
    assert [(field.attr_id, field.name) for field in spec.fields] == [
        (attributes[0].id, "Цвет"),
    ]
    assert [step.key for step in spec.nav_steps] == ["category", "brand", "model"]

    wired = section_spec("accessories", attributes)
    assert wired.max_qty == 5
    assert [step.key for step in wired.steps] == [step.key for step in spec.steps]


@pytest.mark.asyncio
async def test_accessories_fields_follow_category_position(shop_session):
    """Поля аксессуаров не зашиты: порядок — position, новое поле категории попадает в шаги."""
    category = await shop_session.scalar(select(Category).where(Category.name == "Аксессуары"))
    assert category is not None
    shop_session.add(CategoryAttribute(category_id=category.id, name="Цвет", position=1))
    shop_session.add(CategoryAttribute(category_id=category.id, name="Размер", position=0))
    shop_session.add(CategoryAttribute(category_id=category.id, name="Жёсткость", position=2))
    await shop_session.flush()

    loaded = await _attributes(shop_session, "Аксессуары")
    spec = accessories_spec(list(reversed(loaded)))
    names = [step.attr_name for step in spec.steps if isinstance(step, AttributeStep)]

    assert names == ["Размер", "Цвет", "Жёсткость"]
    assert [field.name for field in spec.fields] == ["Размер", "Цвет", "Жёсткость"]
    assert [step.key for step in spec.steps[:3]] == ["category", "brand", "model"]
    assert [step.key for step in spec.nav_steps] == ["category", "brand", "model"]
    assert spec.max_qty == 5
    assert isinstance(spec.steps[-1], QtyStep)
    assert spec.steps[-1].max_qty == 5
