"""Комбинация карточки: первая сборка с остатком, видимые поля, флекс и лимит."""

import pytest

from services.catalog.configurator import (
    Config,
    initial,
    limit,
    matched,
    model_items,
    present_fields,
    value_options,
    visible_fields,
)
from services.catalog.sections import FieldSpec
from services.catalog.stock import StockItem

GRIP = FieldSpec(1, "Хват")
CURVE = FieldSpec(4, "Загиб")
FLEX = FieldSpec(2, "Флекс")
COLOR = FieldSpec(3, "Цвет")
FIELDS = (GRIP, CURVE, FLEX, COLOR)

LEFT = 11
RIGHT = 12
F65 = 21
F70 = 22
F85 = 23
WHITE = 31
BLUE = 33
RED = 32
P92 = 41
STANDARD = 50


def _values(*rows: tuple[int, int, str, str]) -> dict[int, tuple[int, str, str]]:
    return {attr_id: (value_id, name, raw) for attr_id, value_id, name, raw in rows}


def _item(**overrides) -> StockItem:
    data = {
        "batch_id": 1,
        "category_id": 10,
        "category_name": "Клюшки",
        "brand_id": 1,
        "brand_name": "CCM",
        "model_id": 7,
        "model_name": "JetSpeed",
        "photo_file_id": None,
        "values": {},
        "free": 1,
        "price": 15000,
    }
    data.update(overrides)
    return StockItem(**data)


def test_initial_skips_unavailable_first_value():
    """Первая связка с остатком: Левый + флекс 65 без штук не берётся.

    Среди Левый с остатком флекс 70 раньше 85. Загиб есть только у других партий и пропускается.
    """
    gone = _item(
        batch_id=1,
        free=0,
        values=_values(
            (1, LEFT, "Хват", "Левый"),
            (2, F65, "Флекс", "65"),
            (3, WHITE, "Цвет", "Белый"),
            (4, P92, "Загиб", "P92"),
        ),
    )
    right = _item(
        batch_id=2,
        free=3,
        values=_values(
            (1, RIGHT, "Хват", "Правый"),
            (2, F65, "Флекс", "65"),
            (3, RED, "Цвет", "Красный"),
            (4, P92, "Загиб", "P92"),
        ),
    )
    left_hard = _item(
        batch_id=3,
        free=1,
        values=_values(
            (1, LEFT, "Хват", "Левый"),
            (2, F85, "Флекс", "85"),
            (3, BLUE, "Цвет", "Синий"),
        ),
    )
    left_soft = _item(
        batch_id=4,
        free=2,
        values=_values(
            (1, LEFT, "Хват", "Левый"),
            (2, F70, "Флекс", "70"),
            (3, BLUE, "Цвет", "Синий"),
        ),
    )

    config = initial([gone, right, left_hard, left_soft], FIELDS)

    assert config == Config(
        model_id=7,
        picked={1: LEFT, 2: F70, 3: BLUE},
        qty=1,
    )
    assert list(config.picked) == [1, 2, 3]
    assert initial([], FIELDS) is None
    assert initial([gone], FIELDS) is None


def test_visible_fields_hides_single_and_standard():
    """Хват и флекс с двумя значениями видны. Один загиб и цвет «Стандарт» — нет."""
    items = [
        _item(
            batch_id=1,
            values=_values(
                (1, LEFT, "Хват", "Левый"),
                (4, P92, "Загиб", "P92"),
                (2, F70, "Флекс", "70"),
                (3, STANDARD, "Цвет", "Стандарт"),
            ),
        ),
        _item(
            batch_id=2,
            values=_values(
                (1, RIGHT, "Хват", "Правый"),
                (4, P92, "Загиб", "P92"),
                (2, F85, "Флекс", "85"),
                (3, STANDARD, "Цвет", "Стандарт"),
            ),
        ),
    ]
    fields = (*FIELDS, FieldSpec(9, "Размер"))

    assert [field.name for field in present_fields(items, fields)] == [
        "Хват",
        "Загиб",
        "Флекс",
        "Цвет",
    ]
    assert [field.name for field in visible_fields(items, fields)] == ["Хват", "Флекс"]


def test_flex_sorts_as_number():
    """Флекс: 65, 70, 77.5, 85, 100, потом «70/75». Строкой 100 встало бы раньше 65."""
    items = [
        _item(batch_id=1, values=_values((2, 100, "Флекс", "100"))),
        _item(batch_id=2, values=_values((2, 85, "Флекс", "85"))),
        _item(batch_id=3, values=_values((2, 65, "Флекс", "65"))),
        _item(batch_id=4, values=_values((2, 775, "Флекс", "77.5"))),
        _item(batch_id=5, values=_values((2, 70, "Флекс", "70"))),
        _item(batch_id=6, values=_values((2, 7075, "Флекс", "70/75"))),
        _item(batch_id=7, values=_values((2, 70, "Флекс", "70"))),
    ]

    assert value_options(items, FLEX) == [
        (65, "65"),
        (70, "70"),
        (775, "77.5"),
        (85, "85"),
        (100, "100"),
        (7075, "70/75"),
    ]

    colors = [
        _item(batch_id=1, values=_values((3, 2, "Цвет", "Синий"))),
        _item(batch_id=2, values=_values((3, 1, "Цвет", "Белый"))),
        _item(batch_id=3, values=_values((3, 3, "Цвет", "синий"))),
    ]
    assert value_options(colors, COLOR) == [
        (1, "Белый"),
        (2, "Синий"),
        (3, "синий"),
    ]


def test_model_items_keeps_free_order():
    """Чужая модель и партия без остатка выпадают, порядок свободных сохраняется."""
    items = [
        _item(batch_id=1, model_id=7, free=1),
        _item(batch_id=2, model_id=8, free=5),
        _item(batch_id=3, model_id=7, free=0),
        _item(batch_id=4, model_id=7, free=2),
    ]

    assert [item.batch_id for item in model_items(items, 7)] == [1, 4]


def test_limit_caps_stock_across_batches():
    """Потолок режет сумму free подходящих партий. Без потолка — вся сумма. Мимо — 0."""
    config = Config(model_id=7, picked={1: LEFT, 2: F70})
    items = [
        _item(
            batch_id=1,
            free=2,
            values=_values((1, LEFT, "Хват", "Левый"), (2, F70, "Флекс", "70")),
        ),
        _item(
            batch_id=2,
            free=9,
            values=_values((1, RIGHT, "Хват", "Правый"), (2, F70, "Флекс", "70")),
        ),
        _item(
            batch_id=3,
            free=4,
            values=_values((1, LEFT, "Хват", "Левый"), (2, F70, "Флекс", "70")),
        ),
    ]

    assert [item.batch_id for item in matched(items, config)] == [1, 3]
    assert limit(items, config, 3) == 3
    assert limit(items, config, None) == 6
    assert limit(items, config, 100) == 6
    assert limit(items, Config(model_id=7, picked={1: 999}), None) == 0


def test_state_roundtrip():
    """Снимок — списки и int в порядке полей. Обратно собирается та же комбинация."""
    config = Config(model_id=12, picked={4: 140, 1: 101, 3: 133}, qty=2)
    state = config.to_state()

    assert state == {
        "model_id": 12,
        "picked": [[4, 140], [1, 101], [3, 133]],
        "qty": 2,
    }
    assert type(state["picked"]) is list
    assert type(state["picked"][0]) is list
    assert Config.from_state(state) == config
    assert Config.from_state(state).to_state() == state


@pytest.mark.parametrize(
    "payload",
    [
        None,
        [],
        {},
        {"model_id": 1, "qty": 1},
        {"model_id": "1", "picked": [], "qty": 1},
        {"model_id": 1, "picked": {1: 2}, "qty": 1},
        {"model_id": 1, "picked": [[1]], "qty": 1},
        {"model_id": 1, "picked": [[1, "2"]], "qty": 1},
        {"model_id": 1, "picked": [], "qty": 1.0},
        {"model_id": True, "picked": [], "qty": 1},
        {"model_id": 1, "picked": [[1, 2], [1, 3]], "qty": 1},
        {"model_id": None, "picked": [], "qty": 1},
        {"model_id": 1, "picked": [[1, 2]], "qty": True},
    ],
)
def test_from_state_rejects_garbage(payload):
    """Чужой тип, обрезанная пара и повтор поля не становятся комбинацией."""
    with pytest.raises((TypeError, ValueError)):
        Config.from_state(payload)
