from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from db.models import City, ColorOption, CurveOption, FlexOption, GripOption, StickModel

DEFAULT_CITIES = ("Москва", "Санкт-Петербург", "Челябинск")
DEFAULT_COLOR_NAME = "Без цвета"
SHIPMENT_FLEX = ("70", "75", "77", "85", "87", "90", "95", "102")
SHIPMENT_CURVES = ("28", "29", "85", "88", "92")
SHIPMENT_GRIP = "Левый"
# Пустой цвет в таблице — это «Стандарт», его создаёт модель сама.
SHIPMENT_MODELS: dict[str, tuple[str, ...]] = {
    "Recharge": (),
    "Vision 2": (),
    "Unleashed": ("Триколор", "Фиолетовый"),
    "Pulse 2": ("Черно-фиолетовый", "Бело-фиолетовый"),
    "Fuse": ("Триколор", "Зелёный", "Красный"),
    "Pulse": ("Красный", "Ментоловый"),
    "9x4": (),
    "Ghost": (),
    "Jet Speed 9": (
        "Голубой",
        "Зелёный",
        "Красный",
        "Розовый",
        "Серый",
        "Чёрный",
        "Синий",
        "Жёлтый",
        "Оранжевый",
    ),
    "Trigger 10": ("Белый",),
    "Flylite": ("Фиолетовый", "Синий", "Сине-оранжевый", "Триколор", "Красный"),
}


async def seed_shipment_catalog(session: AsyncSession) -> None:
    for name, colors in SHIPMENT_MODELS.items():
        model = await session.scalar(select(StickModel).where(StickModel.name == name))
        if model is None:
            model = StickModel(name=name)
            session.add(model)
            await session.flush()
        await ensure_default_color(session, model)
        existing_colors = set(
            (
                await session.execute(
                    select(ColorOption.name).where(ColorOption.model_id == model.id)
                )
            )
            .scalars()
            .all()
        )
        for color_name in colors:
            if color_name not in existing_colors:
                session.add(ColorOption(model_id=model.id, name=color_name, is_default=False))

    existing_flex = set((await session.execute(select(FlexOption.value))).scalars().all())
    for value in SHIPMENT_FLEX:
        if value not in existing_flex:
            session.add(FlexOption(value=value))

    existing_curves = set((await session.execute(select(CurveOption.name))).scalars().all())
    for name in SHIPMENT_CURVES:
        if name not in existing_curves:
            session.add(CurveOption(name=name))

    grip_exists = await session.scalar(select(GripOption.id).where(GripOption.name == SHIPMENT_GRIP))
    if grip_exists is None:
        session.add(GripOption(name=SHIPMENT_GRIP))


async def seed_cities(session: AsyncSession) -> None:
    existing = (await session.execute(select(City.name))).scalars().all()
    existing_names = set(existing)
    for name in DEFAULT_CITIES:
        if name not in existing_names:
            session.add(City(name=name))


async def ensure_default_color(session: AsyncSession, model: StickModel) -> ColorOption:
    existing = await session.scalar(
        select(ColorOption).where(
            ColorOption.model_id == model.id,
            ColorOption.is_default.is_(True),
        )
    )
    if existing is not None:
        return existing

    color = ColorOption(model_id=model.id, name=DEFAULT_COLOR_NAME, is_default=True)
    session.add(color)
    await session.flush()
    return color
