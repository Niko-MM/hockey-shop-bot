"""Сид: разделы, системные категории, форма, вратарские."""

import pytest
from sqlalchemy import func, select, text

from db.shop_engine import _migrate_shop_schema
from db.shop_models import Category, CategoryAttribute
from db.shop_seed import seed_shop_categories
from services.import_schema import CATEGORY_ALIASES

pytestmark = pytest.mark.asyncio

_STICK_FIELDS = ["Хват", "Загиб", "Флекс", "Цвет"]
_GEAR_NAMES = frozenset({
    "Шлемы",
    "Перчатки",
    "Шорты",
    "Коньки",
    "Термо",
    "Щитки",
    "Нагрудники",
    "Налокотники",
})
_GEAR_FIELDS = [("Размер", 0), ("Цвет", 1)]


async def _category(session, name: str) -> Category:
    category = await session.scalar(select(Category).where(Category.name == name))
    assert category is not None
    return category


async def _fields(session, category_id: int) -> list[str]:
    rows = await session.scalars(
        select(CategoryAttribute.name)
        .where(CategoryAttribute.category_id == category_id)
        .order_by(CategoryAttribute.position, CategoryAttribute.id)
    )
    return list(rows)


async def _field_positions(session, category_id: int) -> list[tuple[str, int]]:
    rows = await session.scalars(
        select(CategoryAttribute)
        .where(CategoryAttribute.category_id == category_id)
        .order_by(CategoryAttribute.position, CategoryAttribute.id)
    )
    return [(row.name, row.position) for row in rows]


async def test_fresh_seed_sets_sections_and_hides_goalie(shop_session):
    """Чистая база: клюшки в своём разделе, вратарские скрыты."""
    sticks = await _category(shop_session, "Клюшки")
    goalie = await _category(shop_session, "Вратарские клюшки")
    accessories = await _category(shop_session, "Аксессуары")

    assert sticks.section == "sticks"
    assert sticks.is_hidden is False
    assert goalie.section == "sticks"
    assert goalie.is_hidden is True
    assert accessories.section == "accessories"
    assert await _fields(shop_session, sticks.id) == _STICK_FIELDS
    assert await _fields(shop_session, goalie.id) == _STICK_FIELDS


async def test_gear_seed_has_size_then_color(shop_session):
    """Чистая база: восемь категорий формы, у каждой «Размер» (0) и «Цвет» (1).

    Каждый алиас листа указывает на одну из них. Повторный сид поля не дублирует.
    """
    categories = (
        await shop_session.scalars(select(Category).where(Category.section == "gear"))
    ).all()
    names = {category.name for category in categories}

    assert len(categories) == 8
    assert names == _GEAR_NAMES
    for category in categories:
        assert await _field_positions(shop_session, category.id) == _GEAR_FIELDS

    assert CATEGORY_ALIASES
    assert set(CATEGORY_ALIASES.values()) <= names

    await seed_shop_categories(shop_session)
    await shop_session.flush()

    for category in categories:
        assert await _field_positions(shop_session, category.id) == _GEAR_FIELDS


async def test_deleted_non_system_category_is_not_restored(shop_session):
    """Удалили «Нагрудники» — повторный сид их не возвращает."""
    chest = await _category(shop_session, "Нагрудники")
    attributes = (
        await shop_session.scalars(
            select(CategoryAttribute).where(CategoryAttribute.category_id == chest.id)
        )
    ).all()
    for attribute in attributes:
        await shop_session.delete(attribute)
    await shop_session.delete(chest)
    await shop_session.flush()

    await seed_shop_categories(shop_session)

    assert await shop_session.scalar(select(Category).where(Category.name == "Нагрудники")) is None


async def test_deleted_system_category_is_not_restored(shop_session):
    """Удалили «Клюшки» — повторный сид их не возвращает."""
    sticks = await _category(shop_session, "Клюшки")
    attributes = (
        await shop_session.scalars(
            select(CategoryAttribute).where(CategoryAttribute.category_id == sticks.id)
        )
    ).all()
    for attribute in attributes:
        await shop_session.delete(attribute)
    await shop_session.delete(sticks)
    await shop_session.flush()

    await seed_shop_categories(shop_session)

    assert await shop_session.scalar(select(Category).where(Category.name == "Клюшки")) is None


async def test_shown_goalie_stays_visible(shop_session):
    """Показанную владельцем вратарскую повторный сид не прячет и раздел не трогает."""
    goalie = await _category(shop_session, "Вратарские клюшки")
    goalie.is_hidden = False
    goalie.section = "gear"
    await shop_session.flush()

    await seed_shop_categories(shop_session)
    await shop_session.refresh(goalie)

    assert goalie.is_hidden is False
    assert goalie.section == "gear"


async def test_migrate_renames_trusy_to_shorty(shop_session):
    """Старое имя «Трусы» становится «Шорты», id сохраняется, повтор безопасен."""
    shorts = await _category(shop_session, "Шорты")
    old_id = shorts.id
    # Сид уже создал «Шорты»: возвращаем старое имя, как в базе до переименования.
    await shop_session.execute(
        text("UPDATE categories SET name = 'Трусы' WHERE id = :id"),
        {"id": old_id},
    )
    await shop_session.flush()
    shop_session.expire_all()

    connection = await shop_session.connection()
    await connection.run_sync(_migrate_shop_schema)
    shop_session.expire_all()

    renamed = await shop_session.scalar(select(Category).where(Category.name == "Шорты"))
    assert renamed is not None
    assert renamed.id == old_id
    assert await shop_session.scalar(select(Category).where(Category.name == "Трусы")) is None
    assert (
        await shop_session.scalar(
            select(func.count()).select_from(Category).where(Category.name.in_(("Шорты", "Трусы")))
        )
        == 1
    )

    connection = await shop_session.connection()
    await connection.run_sync(_migrate_shop_schema)
