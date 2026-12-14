"""Шаги витрины: кнопки без числа штук, флекс идёт числом."""

from services.catalog.selection import Selection
from services.catalog.steps import AttributeStep, BrandStep, CategoryStep, ModelStep, QtyStep
from services.catalog.stock import StockItem


def _item(**overrides) -> StockItem:
    data = {
        "batch_id": 1,
        "category_id": 10,
        "category_name": "Клюшки",
        "brand_id": 1,
        "brand_name": "CCM",
        "model_id": 10,
        "model_name": "JetSpeed",
        "photo_file_id": None,
        "values": {},
        "free": 1,
        "price": 15000,
    }
    data.update(overrides)
    return StockItem(**data)


def test_options_group_without_quantity():
    """Одинаковая фирма — одна кнопка без « · N». Партия с free=0 кнопки не даёт."""
    items = [
        _item(batch_id=1, free=2),
        _item(batch_id=2, free=3),
        _item(
            batch_id=3,
            brand_id=2,
            brand_name="Bauer",
            model_id=11,
            model_name="Flylite",
            free=4,
        ),
        _item(
            batch_id=4,
            brand_id=3,
            brand_name="Warrior",
            model_id=12,
            model_name="Covert",
            free=0,
        ),
    ]

    brands = BrandStep().options(items)
    assert [(option.id, option.title) for option in brands] == [
        (2, "Bauer"),
        (1, "CCM"),
    ]
    assert all(" · " not in option.title for option in brands)

    models = ModelStep().options(items[:2])
    assert [(option.id, option.title) for option in models] == [
        (10, "JetSpeed · 15 000 ₽"),
    ]


def test_category_options_follow_position():
    """Позиция витрины важнее алфавита: «Трусы» (0) раньше «Перчатки» (1)."""
    items = [
        _item(
            batch_id=1,
            category_id=2,
            category_name="Перчатки",
            category_position=1,
            free=1,
        ),
        _item(
            batch_id=2,
            category_id=1,
            category_name="Трусы",
            category_position=0,
            free=2,
        ),
        _item(
            batch_id=3,
            category_id=1,
            category_name="Трусы",
            category_position=0,
            free=3,
        ),
    ]

    options = CategoryStep().options(items)

    assert [(option.id, option.title) for option in options] == [
        (1, "Трусы"),
        (2, "Перчатки"),
    ]


def test_flex_options_sort_as_numbers():
    """Флекс: 65, 70, 75, 85, потом 100. Строковая сортировка поставила бы 100 раньше 85."""
    flex = AttributeStep(5, "Флекс")
    items = [
        _item(batch_id=1, free=1, values={5: (85, "Флекс", "85")}),
        _item(batch_id=2, free=2, values={5: (70, "Флекс", "70")}),
        _item(batch_id=3, free=1, values={5: (65, "Флекс", "65")}),
        _item(batch_id=4, free=1, values={5: (75, "Флекс", "75")}),
        _item(batch_id=5, free=2, values={5: (70, "Флекс", "70")}),
        _item(batch_id=6, free=1, values={5: (100, "Флекс", "100")}),
        _item(batch_id=7, free=1, values={5: (7075, "Флекс", "70/75")}),
    ]

    options = flex.options(items)

    assert [option.title for option in options] == [
        "65",
        "70",
        "75",
        "85",
        "100",
        "70/75",
    ]
    assert flex.question(Selection(section="sticks"), items) == "JetSpeed. Какой флекс?"


def test_other_attribute_sorts_by_name():
    """Хват не число: кнопки по имени, штуки тоже складываются."""
    grip = AttributeStep(3, "Хват")
    items = [
        _item(batch_id=1, free=2, values={3: (30, "Хват", "Правый")}),
        _item(batch_id=2, free=1, values={3: (31, "Хват", "Левый")}),
        _item(batch_id=3, free=4, values={3: (30, "Хват", "Правый")}),
    ]

    assert [(option.id, option.title) for option in grip.options(items)] == [
        (31, "Левый"),
        (30, "Правый"),
    ]


def test_model_with_separator_sorts_by_full_name():
    """«A · B» сортируется целиком: кусок до « · » и меньший id порядок не переставляют."""
    items = [
        _item(batch_id=1, model_id=1, model_name="A · Z", free=1),
        _item(batch_id=2, model_id=2, model_name="A · B", free=2),
    ]

    models = ModelStep().options(items)

    assert [option.title for option in models] == [
        "A · B · 15 000 ₽",
        "A · Z · 15 000 ₽",
    ]
    assert [option.id for option in models] == [2, 1]


def test_model_options_show_price_range():
    """Одна цена, вилка «от» минимума. Партия без остатка в цену не входит.

    «Стандарт» показывает фирму. Порядок — имя, затем id: более дешёвая кнопка не поднимается.
    """
    items = [
        _item(
            batch_id=1,
            brand_id=2,
            brand_name="Bauer",
            model_id=11,
            model_name="Flylite",
            free=1,
            price=7000,
        ),
        _item(
            batch_id=2,
            brand_id=2,
            brand_name="Bauer",
            model_id=11,
            model_name="Flylite",
            free=0,
            price=3000,
        ),
        _item(
            batch_id=3,
            brand_id=1,
            brand_name="CCM",
            model_id=20,
            model_name="Fuse",
            free=2,
            price=7000,
        ),
        _item(
            batch_id=4,
            brand_id=1,
            brand_name="CCM",
            model_id=20,
            model_name="Fuse",
            free=1,
            price=6500,
        ),
        _item(
            batch_id=5,
            brand_id=2,
            brand_name="Bauer",
            model_id=12,
            model_name="Стандарт",
            free=3,
            price=4000,
        ),
        _item(batch_id=6, model_id=8, model_name="Alpha", free=1, price=1000),
        _item(batch_id=7, model_id=7, model_name="Alpha", free=1, price=9000),
    ]

    models = ModelStep().options(items)

    assert [(option.id, option.title) for option in models] == [
        (7, "Alpha · 9 000 ₽"),
        (8, "Alpha · 1 000 ₽"),
        (12, "Bauer · 4 000 ₽"),
        (11, "Flylite · 7 000 ₽"),
        (20, "Fuse · от 6 500 ₽"),
    ]


def test_apply_marks_step_done():
    """apply пишет ключ шага. auto=True попадает в Selection.auto, повторно шаг уже выполнен."""
    selection = Selection(section="sticks")
    brand = BrandStep()
    assert not brand.is_done(selection)

    brand.apply(selection, 4, auto=True)

    assert brand.is_done(selection)
    assert selection.brand_id == 4
    assert selection.auto == {"brand"}

    flex = AttributeStep(5, "Флекс")
    flex.apply(selection, 50)
    assert flex.is_done(selection)
    assert selection.picked == [(5, 50)]
    assert "attr:5" not in selection.auto


def test_qty_is_capped_by_max_and_stock():
    """Клюшек не больше 3 и не больше free. Без потолка кнопки идут до остатка."""
    sticks = [_item(batch_id=1, free=2), _item(batch_id=2, free=8)]
    assert [option.id for option in QtyStep(3).options(sticks)] == [1, 2, 3]
    assert [option.title for option in QtyStep(3).options(sticks)] == ["1", "2", "3"]

    short = [_item(free=2)]
    assert [option.id for option in QtyStep(3).options(short)] == [1, 2]

    assert [option.id for option in QtyStep(None).options(short)] == [1, 2]
    assert QtyStep(3).question(Selection(section="sticks"), short) == "JetSpeed. Сколько клюшек?"


def test_question_lists_model_and_picked_values():
    """После хвата и загиба вопрос флекса содержит оба. Вопрос загиба не показывает флекс."""
    grip_id, curve_id, flex_id = 3, 4, 5
    items = [
        _item(
            model_name="Vapor 3X",
            values={
                flex_id: (50, "Флекс", "70"),
                grip_id: (30, "Хват", "левый"),
                curve_id: (40, "Загиб", "P28"),
            },
        )
    ]

    curve_text = AttributeStep(curve_id, "Загиб").question(
        Selection(section="sticks", picked=[(grip_id, 30)]),
        items,
    )
    assert curve_text == "Vapor 3X · левый. Какой загиб?"
    assert "флекс" not in curve_text.casefold()

    flex_text = AttributeStep(flex_id, "Флекс").question(
        Selection(section="sticks", picked=[(grip_id, 30), (curve_id, 40)]),
        items,
    )
    assert flex_text == "Vapor 3X · левый · P28. Какой флекс?"

    qty_text = QtyStep(3).question(
        Selection(
            section="sticks",
            picked=[(grip_id, 30), (curve_id, 40), (flex_id, 50)],
        ),
        items,
    )
    assert qty_text == "Vapor 3X · левый · P28 · 70. Сколько клюшек?"


def test_standard_brand_and_value_hidden_from_questions():
    """Фирма «Стандарт» не входит в вопрос модели, « стандарт » — в заголовок поля."""
    color_id, size_id = 7, 8
    items = [
        _item(
            category_id=20,
            category_name="Грип-лента и ручки",
            brand_name="Стандарт",
            model_name="Lizard Skins",
            values={
                color_id: (70, "Цвет", " стандарт "),
                size_id: (80, "Размер", "M"),
            },
        )
    ]
    selection = Selection(section="accessories", category_id=20)

    assert ModelStep().question(selection, items) == "Грип-лента и ручки. Какая модель?"

    text = AttributeStep(size_id, "Размер").question(
        Selection(section="accessories", category_id=20, picked=[(color_id, 70)]),
        items,
    )
    assert text == "Lizard Skins. Размер?"
    assert "стандарт" not in text.casefold()


def test_empty_items_say_nothing_in_stock():
    """Нет позиций — не «какая фирма», а «Пока нет»."""
    selection = Selection(section="sticks")
    assert BrandStep().question(selection, []) == "Клюшки.\n\nПока нет."
    assert not BrandStep().is_done(selection)
