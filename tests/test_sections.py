"""Разделы: у шлема поля категории, у клюшек категория и фиксированный порядок полей."""

import pytest
from sqlalchemy import select

from db.shop_models import Category, CategoryAttribute
from services.catalog.sections import accessories_spec, gear_spec, sticks_spec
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
    """Шлем: категория, фирма, модель, «Размер» из CategoryAttribute, одна штука."""
    attributes = await _attributes(shop_session, "Шлемы")
    spec = gear_spec(attributes)

    assert spec.section == "gear"
    assert spec.title == "Форма"
    assert spec.max_qty == 1
    assert [step.key for step in spec.steps] == [
        "category",
        "brand",
        "model",
        f"attr:{attributes[0].id}",
        "qty",
    ]
    size = spec.steps[3]
    assert isinstance(size, AttributeStep)
    assert size.attr_name == "Размер"
    qty = spec.steps[-1]
    assert isinstance(qty, QtyStep)
    assert qty.max_qty == 1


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

    spec = gear_spec(await _attributes(shop_session, "Перчатки"))
    names = [step.attr_name for step in spec.steps if isinstance(step, AttributeStep)]

    assert names == ["Цвет", "Размер", "Жёсткость"]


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

    spec = sticks_spec(await _attributes(shop_session, "Клюшки"))
    names = [step.attr_name for step in spec.steps if isinstance(step, AttributeStep)]

    assert spec.section == "sticks"
    assert spec.title == "Клюшки"
    assert spec.max_qty == 3
    assert [step.key for step in spec.steps[:3]] == ["category", "brand", "model"]
    assert names == ["Хват", "Загиб", "Флекс", "Цвет"]
    assert spec.steps[-1].key == "qty"
    assert isinstance(spec.steps[-1], QtyStep)
    assert spec.steps[-1].max_qty == 3


def test_accessories_are_brand_model_and_open_qty():
    """Аксессуары без полей. Потолка количества нет — его задаёт остаток."""
    spec = accessories_spec()

    assert spec.section == "accessories"
    assert spec.title == "Аксессуары"
    assert spec.max_qty is None
    assert [step.key for step in spec.steps] == ["brand", "model", "qty"]
    qty = spec.steps[-1]
    assert isinstance(qty, QtyStep)
    assert qty.max_qty is None
