"""Правило показа фото: один цвет сразу после модели, несколько — после цвета."""

from services.catalog.photo import photo_for, photos_for
from services.catalog.selection import Selection
from services.catalog.stock import StockItem

_GRIP = 1
_COLOR = 4


def _item(**overrides) -> StockItem:
    data = {
        "batch_id": 1,
        "category_id": 1,
        "category_name": "Клюшки",
        "brand_id": 1,
        "brand_name": "Bauer",
        "model_id": 8,
        "model_name": "Supreme",
        "photo_file_id": None,
        "values": {},
        "free": 1,
        "price": 15000,
    }
    data.update(overrides)
    return StockItem(**data)


def test_standard_color_shows_photo_on_grip_step():
    """Один «Стандарт» — фото уже на шаге хвата. Чужая модель с цветами не мешает."""
    standard = _item(
        photo_file_id="std-photo",
        values={
            _GRIP: (10, "Хват", "левый"),
            _COLOR: (40, "Цвет", "Стандарт"),
        },
    )
    other = _item(
        batch_id=2,
        model_id=9,
        model_name="Flylite",
        photo_file_id="other-black",
        values={_COLOR: (41, "Цвет", "чёрный")},
    )
    other_white = _item(
        batch_id=3,
        model_id=9,
        model_name="Flylite",
        photo_file_id="other-white",
        values={_COLOR: (42, "Цвет", "белый")},
    )
    selection = Selection(section="sticks", category_id=1, brand_id=1, model_id=8)

    assert photo_for([standard, other, other_white], selection) == "std-photo"


def test_two_colors_hide_photo_until_color():
    """Два цвета — None до выбора цвета, после — фото выбранного цвета."""
    black = _item(
        batch_id=1,
        photo_file_id="color-black",
        values={
            _GRIP: (10, "Хват", "левый"),
            _COLOR: (41, "Цвет", "чёрный"),
        },
    )
    white = _item(
        batch_id=2,
        photo_file_id="color-white",
        values={
            _GRIP: (10, "Хват", "левый"),
            _COLOR: (42, "Цвет", "белый"),
        },
    )
    items = [black, white]
    selection = Selection(section="sticks", category_id=1, brand_id=1, model_id=8)

    assert photo_for(items, selection) is None
    selection.pick(f"attr:{_GRIP}", 10)
    assert photo_for(items, selection) is None
    selection.pick(f"attr:{_COLOR}", 41)
    assert photo_for(items, selection) == "color-black"


def test_color_without_own_photo_uses_model_photo():
    """У цвета нет своего снимка — в остатке уже фото модели, его и отдаём."""
    black = _item(
        batch_id=1,
        photo_file_id="color-black",
        values={_COLOR: (41, "Цвет", "чёрный")},
    )
    white = _item(
        batch_id=2,
        photo_file_id="model-supreme",
        values={_COLOR: (42, "Цвет", "белый")},
    )
    selection = Selection(section="sticks", category_id=1, brand_id=1, model_id=8)
    selection.pick(f"attr:{_COLOR}", 42)

    assert photo_for([black, white], selection) == "model-supreme"


def test_accessory_shows_photo_after_model():
    """У аксессуара нет поля «Цвет» — фото сразу после модели и не раньше."""
    tape = _item(
        category_id=3,
        category_name="Аксессуары",
        brand_name="Howies",
        model_name="Лента",
        photo_file_id="tape-photo",
    )

    assert photo_for([tape], Selection(section="accessories", brand_id=1)) is None
    chosen = Selection(section="accessories", brand_id=1, model_id=8)
    assert photo_for([tape], chosen) == "tape-photo"


def test_three_photos_return_all_file_ids():
    """Позиция с тремя снимками отдаёт кортеж из трёх file_id."""
    stick = _item(photo_file_ids=("shot-1", "shot-2", "shot-3"))
    selection = Selection(section="sticks", category_id=1, brand_id=1, model_id=8)

    assert photos_for([stick], selection) == ("shot-1", "shot-2", "shot-3")
