from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from db.shop_models import Category, CategoryAttribute

_STICK_FIELDS = ("Хват", "Загиб", "Флекс", "Цвет")
_GEAR_FIELDS = ("Размер", "Цвет")

# Имя, раздел и поля, которые делят остаток. Значения полей владелец заведёт сам.
CATEGORIES: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("Клюшки", "sticks", _STICK_FIELDS),
    ("Вратарские клюшки", "sticks", _STICK_FIELDS),
    ("Перчатки", "gear", _GEAR_FIELDS),
    ("Трусы", "gear", _GEAR_FIELDS),
    ("Термо", "gear", _GEAR_FIELDS),
    ("Коньки", "gear", _GEAR_FIELDS),
    ("Налокотники", "gear", _GEAR_FIELDS),
    ("Шлемы", "gear", _GEAR_FIELDS),
    ("Щитки", "gear", _GEAR_FIELDS),
    ("Нагрудники", "gear", _GEAR_FIELDS),
    ("Аксессуары", "accessories", ()),
)

SYSTEM_CATEGORIES = ("Клюшки", "Вратарские клюшки", "Аксессуары")


async def seed_shop_categories(session: AsyncSession) -> None:
    """Системные категории создаёт, если их нет. Остальные — только в пустую таблицу.

    Скрытие и раздел уже существующих категорий не меняет.
    «Вратарские клюшки» при создании скрыты.
    """
    total = int(await session.scalar(select(func.count()).select_from(Category)) or 0)
    rows = CATEGORIES if total == 0 else tuple(
        row for row in CATEGORIES if row[0] in SYSTEM_CATEGORIES
    )
    next_position = 0
    if total:
        max_position = await session.scalar(select(func.max(Category.position)))
        next_position = 0 if max_position is None else int(max_position) + 1

    for index, (name, section, attributes) in enumerate(rows):
        category = await session.scalar(select(Category).where(Category.name == name))
        if category is None:
            position = index if total == 0 else next_position
            if total:
                next_position += 1
            category = Category(
                name=name,
                position=position,
                section=section,
                is_hidden=name == "Вратарские клюшки",
            )
            session.add(category)
            await session.flush()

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
