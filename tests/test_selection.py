"""Выбор покупателя: снимок FSM и шаг назад после автоматического хвата."""

import json

from services.catalog.selection import Selection
from services.catalog.stock import StockItem


def _item(**overrides) -> StockItem:
    data = {
        "batch_id": 1,
        "category_id": 10,
        "category_name": "Клюшки",
        "brand_id": 4,
        "brand_name": "Bauer",
        "model_id": 8,
        "model_name": "Flylite",
        "photo_file_id": None,
        "values": {3: (30, "Хват", "Левый"), 5: (50, "Флекс", "70")},
        "free": 2,
        "price": 15000,
    }
    data.update(overrides)
    return StockItem(**data)


def test_state_roundtrip():
    """to_state кладёт только JSON-примитивы, from_state собирает тот же выбор."""
    selection = Selection(section="sticks")
    selection.pick("brand", 4)
    selection.pick("model", 8)
    selection.pick("attr:3", 30, auto=True)
    selection.pick("qty", 2)

    state = selection.to_state()

    assert state["picked"] == [[3, 30]]
    assert all(isinstance(pair, list) for pair in state["picked"])
    assert state["auto"] == ["attr:3"]
    assert isinstance(state["auto"], list)
    restored = Selection.from_state(json.loads(json.dumps(state)))
    assert restored == selection
    assert restored.to_state() == state


def test_back_after_auto_step_returns_to_model():
    """Авто-хват после модели: назад возвращает к модели, а не останавливается на хвате."""
    selection = Selection(section="sticks")
    selection.pick("brand", 1)
    selection.pick("model", 2)
    selection.pick("attr:7", 70, auto=True)

    selection.back()

    assert selection.brand_id == 1
    assert selection.model_id is None
    assert selection.picked == []
    assert selection.auto == set()
    assert selection.qty == 0


def test_back_keeps_auto_step_before_later_manual():
    """Ручной цвет после авто-хвата: назад снимает цвет, хват остаётся."""
    selection = Selection(section="sticks")
    selection.pick("brand", 1)
    selection.pick("model", 2)
    selection.pick("attr:7", 70, auto=True)
    selection.pick("attr:8", 80)

    selection.back()

    assert selection.model_id == 2
    assert selection.brand_id == 1
    assert selection.picked == [(7, 70)]
    assert selection.auto == {"attr:7"}


def test_matches_selected_fields():
    """Совпадает категория, фирма, модель и выбранные поля. Чужой хват и пустое поле — нет."""
    item = _item()
    chosen = Selection(section="sticks")
    chosen.pick("category", 10)
    chosen.pick("brand", 4)
    chosen.pick("model", 8)
    chosen.pick("attr:3", 30, auto=True)
    assert chosen.matches(item)

    other_grip = Selection(section="sticks")
    other_grip.pick("brand", 4)
    other_grip.pick("attr:3", 99)
    assert not other_grip.matches(item)

    other_category = Selection(section="gear")
    other_category.pick("category", 11)
    assert not other_category.matches(item)

    assert Selection(section="sticks").matches(item)
    assert not chosen.matches(_item(values={}))
