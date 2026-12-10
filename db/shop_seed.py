from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from db.shop_models import Category, CategoryAttribute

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
    """Кладёт десять категорий и их поля, если их ещё нет.

    Порядок кнопок и скрытие уже существующих категорий не меняет.
    Размеры и флексы не придумывает.
    """
    for position, (name, attributes) in enumerate(CATEGORIES):
        category = await session.scalar(select(Category).where(Category.name == name))
        if category is None:
            category = Category(name=name, position=position)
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
