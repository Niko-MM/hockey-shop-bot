"""Пайплайн: один хват пропускается, «Назад» с карточки — на последний ручной вопрос."""

from services.catalog.pipeline import Pipeline
from services.catalog.sections import sticks_spec
from services.catalog.selection import Selection
from services.catalog.steps import AttributeStep
from services.catalog.stock import StockItem

GRIP = 1
COLOR = 2
FLEX = 3
CURVE = 4


class _Field:
    def __init__(self, field_id: int, name: str, position: int) -> None:
        self.id = field_id
        self.name = name
        self.position = position


def _spec():
    return sticks_spec(
        [
            _Field(GRIP, "Хват", 0),
            _Field(COLOR, "Цвет", 1),
            _Field(FLEX, "Флекс", 2),
            _Field(CURVE, "Загиб", 3),
        ]
    )


def _stick(
    *,
    batch_id: int,
    flex: str,
    flex_id: int,
    free: int = 1,
    grip: tuple[str, int] = ("Левый", 10),
    color: tuple[str, int] = ("Белый", 20),
    curve: tuple[str, int] = ("P28", 40),
    brand_id: int = 4,
    brand_name: str = "Bauer",
    model_id: int = 8,
    model_name: str = "Flylite",
) -> StockItem:
    return StockItem(
        batch_id=batch_id,
        category_id=1,
        category_name="Клюшки",
        brand_id=brand_id,
        brand_name=brand_name,
        model_id=model_id,
        model_name=model_name,
        photo_file_id=None,
        values={
            GRIP: (grip[1], "Хват", grip[0]),
            COLOR: (color[1], "Цвет", color[0]),
            FLEX: (flex_id, "Флекс", flex),
            CURVE: (curve[1], "Загиб", curve[0]),
        },
        free=free,
        price=15000,
    )


def test_single_grip_is_skipped():
    """Один хват выбирается сам. Два загиба — останавливаемся на загибе, хват уже в auto."""
    items = [
        _stick(batch_id=1, flex="70", flex_id=30, curve=("P28", 40)),
        _stick(batch_id=2, flex="70", flex_id=30, curve=("P92", 41)),
    ]
    selection = Selection(section="sticks")
    selection.pick("category", 1)
    selection.pick("brand", 4)
    selection.pick("model", 8)

    step = Pipeline(_spec()).next_step(items, selection)

    assert isinstance(step, AttributeStep)
    assert step.attr_name == "Загиб"
    assert selection.picked == [(GRIP, 10)]
    assert selection.auto == {f"attr:{GRIP}"}
    assert selection.category_id == 1
    assert selection.brand_id == 4
    assert selection.model_id == 8


def test_back_from_card_returns_to_last_manual_question():
    """Карточка после авто-цвета и авто-количества. Назад снова спрашивает флекс, хват и загиб остаются."""
    items = [
        _stick(batch_id=1, flex="70", flex_id=30, free=1),
        _stick(batch_id=2, flex="85", flex_id=31, free=1),
    ]
    pipeline = Pipeline(_spec())
    selection = Selection(section="sticks")
    selection.pick("category", 1)
    selection.pick("brand", 4)
    selection.pick("model", 8)

    flex = pipeline.next_step(items, selection)
    assert isinstance(flex, AttributeStep)
    assert flex.attr_name == "Флекс"
    flex.apply(selection, 30)

    assert pipeline.next_step(items, selection) is None
    assert selection.qty == 1
    assert f"attr:{GRIP}" in selection.auto
    assert f"attr:{CURVE}" in selection.auto
    assert "qty" in selection.auto

    pipeline.back(selection)
    again = pipeline.next_step(items, selection)

    assert isinstance(again, AttributeStep)
    assert again.attr_name == "Флекс"
    assert selection.qty == 0
    assert selection.picked == [(GRIP, 10), (CURVE, 40)]
    assert selection.auto == {f"attr:{GRIP}", f"attr:{CURVE}"}
    assert selection.category_id == 1
    assert selection.brand_id == 4
    assert selection.model_id == 8


def test_single_category_opens_on_brands():
    """Одна категория выбирается сама. Первый вопрос — фирма, «Назад» возвращает к ней."""
    items = [
        _stick(batch_id=1, flex="70", flex_id=30, brand_id=4, brand_name="Bauer"),
        _stick(batch_id=2, flex="70", flex_id=30, brand_id=5, brand_name="CCM"),
    ]
    pipeline = Pipeline(_spec())
    selection = Selection(section="sticks")

    step = pipeline.next_step(items, selection)

    assert step is not None
    assert step.key == "brand"
    assert selection.category_id == 1
    assert selection.auto == {"category"}
    assert selection.brand_id is None

    step.apply(selection, 4)
    pipeline.back(selection)
    again = pipeline.next_step(items, selection)

    assert again is not None
    assert again.key == "brand"
    assert selection.category_id == 1
    assert selection.auto == {"category"}
    assert selection.brand_id is None


def test_empty_stock_says_nothing_yet():
    """Пустой остаток не выбирает категорию сам и говорит «Пока нет»."""
    pipeline = Pipeline(_spec())
    selection = Selection(section="sticks")

    step = pipeline.next_step([], selection)

    assert step is not None
    assert step.key == "category"
    assert step.question(selection, pipeline.filter([], selection)) == "Клюшки.\n\nПока нет."
    assert selection.category_id is None
    assert selection.brand_id is None
    assert selection.auto == set()


def test_filter_keeps_only_matching_items():
    """Фильтр оставляет позиции выбранной фирмы и не меняет выбор."""
    items = [
        _stick(batch_id=1, flex="70", flex_id=30, brand_id=4, brand_name="Bauer"),
        _stick(batch_id=2, flex="70", flex_id=30, brand_id=5, brand_name="CCM"),
    ]
    selection = Selection(section="sticks")
    selection.pick("brand", 4)

    matched = Pipeline(_spec()).filter(items, selection)

    assert [item.batch_id for item in matched] == [1]
    assert selection.brand_id == 4
