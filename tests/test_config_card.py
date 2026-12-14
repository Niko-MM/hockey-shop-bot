"""Карточка комбинации: текст, сводка, цена, фото и кнопки значений."""

from services.catalog.config_card import ConfigCard, FieldRow, ValueButton, price_line
from services.catalog.configurator import Config
from services.catalog.sections import FieldSpec
from services.catalog.stock import StockItem

GRIP = FieldSpec(1, "Хват")
CURVE = FieldSpec(4, "Загиб")
FLEX = FieldSpec(2, "Флекс")
COLOR = FieldSpec(3, "Цвет")
FIELDS = (GRIP, CURVE, FLEX, COLOR)

LEFT = 11
F70 = 22
F77 = 24
BLUE = 33
RED = 32
P28 = 41
STANDARD = 50

PICKED = {1: STANDARD, 4: P28, 2: F70, 3: BLUE}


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
        "values": _values(
            (3, BLUE, "Цвет", "Синий"),
            (1, STANDARD, "Хват", "Стандарт"),
            (2, F70, "Флекс", "70"),
            (4, P28, "Загиб", "28"),
        ),
        "free": 1,
        "price": 7000,
    }
    data.update(overrides)
    return StockItem(**data)


def _config(qty: int = 1, picked: dict[int, int] | None = None) -> Config:
    return Config(model_id=7, picked=dict(PICKED if picked is None else picked), qty=qty)


def test_single_value_is_in_text_and_summary_but_not_in_rows():
    """Единственный загиб «28» есть в тексте и сводке, кнопки ему нет.

    Поле со значением «Стандарт» скрыто и там, и там, и в рядах.
    Активна выбранная кнопка, даже если по алфавиту она не первая.
    """
    blue = _item(batch_id=1)
    red = _item(
        batch_id=2,
        price=7500,
        values=_values(
            (1, STANDARD, "Хват", "Стандарт"),
            (4, P28, "Загиб", "28"),
            (2, F77, "Флекс", "77"),
            (3, RED, "Цвет", "Красный"),
        ),
    )
    card = ConfigCard.build([blue, red], FIELDS, _config(), max_qty=3)

    assert card.text == (
        "CCM · JetSpeed\n"
        "Загиб: 28\n"
        "Флекс: 70\n"
        "Цвет: Синий\n"
        "\n"
        "Цена: 7 000 ₽"
    )
    assert card.summary == (
        "CCM · JetSpeed\n"
        "Загиб: 28\n"
        "Флекс: 70\n"
        "Цвет: Синий\n"
        "Цена: 7 000 ₽\n"
        "Количество: 1"
    )
    assert "стандарт" not in card.text.casefold()
    assert "стандарт" not in card.summary.casefold()
    assert "Хват" not in card.text
    assert "Хват" not in card.summary
    assert card.rows == (
        FieldRow(
            FLEX,
            (
                ValueButton(F70, "70", True),
                ValueButton(F77, "77", False),
            ),
        ),
        FieldRow(
            COLOR,
            (
                ValueButton(RED, "Красный", False),
                ValueButton(BLUE, "Синий", True),
            ),
        ),
    )
    assert card.qty == 1
    assert card.limit == 1
    assert card.total == 7000


def test_standard_option_button_is_titled_basic():
    """«Стандарт» среди нескольких значений — кнопка «Базовый», в тексте его нет.

    Пока выбран обычный хват, активна его кнопка. Единичный загиб остаётся строкой.
    """
    basic = _item(batch_id=1)
    left = _item(
        batch_id=2,
        values=_values(
            (1, LEFT, "Хват", "Левый"),
            (4, P28, "Загиб", "28"),
            (2, F70, "Флекс", "70"),
            (3, BLUE, "Цвет", "Синий"),
        ),
    )
    items = [basic, left]
    left_card = ConfigCard.build(
        items,
        FIELDS,
        _config(picked={1: LEFT, 4: P28, 2: F70, 3: BLUE}),
        max_qty=3,
    )
    basic_card = ConfigCard.build(items, FIELDS, _config(), max_qty=3)

    assert left_card.rows == (
        FieldRow(
            GRIP,
            (
                ValueButton(LEFT, "Левый", True),
                ValueButton(STANDARD, "Базовый", False),
            ),
        ),
    )
    assert "Хват: Левый" in left_card.text
    assert "Загиб: 28" in left_card.text
    assert "Загиб: 28" in left_card.summary
    assert "стандарт" not in left_card.text.casefold()
    assert basic_card.rows[0].buttons[1].active is True
    assert "Хват" not in basic_card.text
    assert "Базовый" not in basic_card.text
    assert "стандарт" not in basic_card.text.casefold()
    assert "стандарт" not in basic_card.summary.casefold()


def test_price_line_formats_one_part_mixed_batches_and_glued_prices():
    """Одна штука без множителя, несколько одной цены — с итогом, разные цены — суммой частей.

    Соседние одинаковые цены склеиваются. Такая же цена после другой остаётся отдельной.
    Из партии берётся не больше её free и не больше оставшихся штук.
    """
    one = _item(batch_id=1, free=2, price=7000)
    cheap = _item(batch_id=2, free=1, price=7000)
    dear = _item(batch_id=3, free=1, price=7500)
    wide = _item(batch_id=4, free=4, price=7500)
    again = _item(batch_id=5, free=1, price=7000)

    assert price_line([one], 1) == ("Цена: 7 000 ₽", 7000)
    assert price_line([one], 2) == ("Цена: 7 000 ₽ × 2 шт = 14 000 ₽", 14000)
    assert price_line([cheap, dear], 2) == (
        "Цена: 7 000 ₽ × 1 шт + 7 500 ₽ × 1 шт = 14 500 ₽",
        14500,
    )
    assert price_line([cheap, one], 3) == ("Цена: 7 000 ₽ × 3 шт = 21 000 ₽", 21000)
    assert price_line([cheap, dear, again], 3) == (
        "Цена: 7 000 ₽ × 1 шт + 7 500 ₽ × 1 шт + 7 000 ₽ × 1 шт = 21 500 ₽",
        21500,
    )
    assert price_line([cheap, wide], 3) == (
        "Цена: 7 000 ₽ × 1 шт + 7 500 ₽ × 2 шт = 22 000 ₽",
        22000,
    )


def test_card_puts_batch_price_into_text_summary_and_total():
    """1 и 2 штуки одной партии и смесь двух цен попадают в текст, сводку и total.

    Чужая партия между ними в сумму и в заголовок не входит. Лимит — потолок и остаток.
    """
    item = _item(free=5, price=7000)
    one = ConfigCard.build([item], FIELDS, _config(qty=1), 3)
    two = ConfigCard.build([item], FIELDS, _config(qty=2), 3)

    assert one.text == (
        "CCM · JetSpeed\n"
        "Загиб: 28\n"
        "Флекс: 70\n"
        "Цвет: Синий\n"
        "\n"
        "Цена: 7 000 ₽"
    )
    assert one.summary == (
        "CCM · JetSpeed\n"
        "Загиб: 28\n"
        "Флекс: 70\n"
        "Цвет: Синий\n"
        "Цена: 7 000 ₽\n"
        "Количество: 1"
    )
    assert one.total == 7000
    assert one.qty == 1
    assert one.limit == 3
    assert one.rows == ()
    assert "стандарт" not in one.text.casefold()

    assert two.text == (
        "CCM · JetSpeed\n"
        "Загиб: 28\n"
        "Флекс: 70\n"
        "Цвет: Синий\n"
        "\n"
        "Цена: 7 000 ₽ × 2 шт = 14 000 ₽"
    )
    assert two.summary == (
        "CCM · JetSpeed\n"
        "Загиб: 28\n"
        "Флекс: 70\n"
        "Цвет: Синий\n"
        "Цена: 7 000 ₽ × 2 шт = 14 000 ₽\n"
        "Количество: 2"
    )
    assert two.total == 14000
    assert two.qty == 2

    other = _item(
        batch_id=9,
        model_name="Tacks",
        free=4,
        price=1000,
        values=_values(
            (1, STANDARD, "Хват", "Стандарт"),
            (4, P28, "Загиб", "28"),
            (2, F77, "Флекс", "77"),
            (3, RED, "Цвет", "Красный"),
        ),
    )
    low = _item(batch_id=1, free=1, price=7000)
    high = _item(batch_id=2, free=1, price=7500)
    mixed = ConfigCard.build([other, low, high], FIELDS, _config(qty=2), 3)

    assert mixed.text.endswith("Цена: 7 000 ₽ × 1 шт + 7 500 ₽ × 1 шт = 14 500 ₽")
    assert mixed.summary.endswith(
        "Цена: 7 000 ₽ × 1 шт + 7 500 ₽ × 1 шт = 14 500 ₽\nКоличество: 2"
    )
    assert "Загиб: 28" in mixed.text
    assert "Загиб: 28" in mixed.summary
    assert mixed.total == 14500
    assert mixed.limit == 2
    assert mixed.qty == 2
    assert "Tacks" not in mixed.text
    assert "1 000" not in mixed.text


def test_photo_comes_from_the_matching_batch_album():
    """Первый снимок первой подходящей партии с фото. Общее фото чужой партии не берётся.

    Нет ни одного file_id у подходящих — None.
    """
    foreign = _item(
        batch_id=1,
        model_name="Tacks",
        photo_file_ids=("AgAC_general",),
        values=_values(
            (1, STANDARD, "Хват", "Стандарт"),
            (4, P28, "Загиб", "28"),
            (2, F70, "Флекс", "70"),
            (3, RED, "Цвет", "Красный"),
        ),
    )
    bare = _item(batch_id=2, photo_file_id=None, photo_file_ids=())
    color = _item(batch_id=3, photo_file_ids=("AgAC_blue", "AgAC_side"))
    later = _item(batch_id=4, photo_file_ids=("AgAC_later",))
    card = ConfigCard.build([foreign, bare, color, later], FIELDS, _config(), None)
    empty = ConfigCard.build([bare], FIELDS, _config(), None)

    assert card.photo == "AgAC_blue"
    assert "Tacks" not in card.text
    assert card.limit == 3
    assert empty.photo is None
