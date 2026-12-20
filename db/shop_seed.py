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
    ("Шорты", "gear", _GEAR_FIELDS),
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
    """Создаёт категории только если таблица categories пуста.

    Иначе ничего не делает: удалённые не восстанавливает,
    атрибуты уже существующих не меняет.
    «Вратарские клюшки» при создании скрыты.
    """
    total = int(await session.scalar(select(func.count()).select_from(Category)) or 0)
    if total:
        return

    for index, (name, section, attributes) in enumerate(CATEGORIES):
        category = Category(
            name=name,
            position=index,
            section=section,
            is_hidden=name == "Вратарские клюшки",
        )
        session.add(category)
        await session.flush()
        for attr_position, attr_name in enumerate(attributes):
            session.add(
                CategoryAttribute(
                    category_id=category.id,
                    name=attr_name,
                    position=attr_position,
                )
            )
