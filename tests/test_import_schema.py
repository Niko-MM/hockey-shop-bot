from services.import_schema import (
    AccessoriesSchema,
    GearSchema,
    ImportRow,
    RowError,
    SticksSchema,
    canonical_category,
)
from utils.sheet import iter_sheet_rows

STICK_CELLS = {
    "фирма": "Bauer",
    "модель": "Flylite",
    "хват": "левый",
    "флекс": "77",
    "загиб": "P92",
    "количество": "9",
    "цена продажи": "12 990 ₽",
}


def test_sticks_blank_color_is_standard():
    schema = SticksSchema("sticks-gid")

    assert schema.section == "sticks"
    assert schema.gid == "sticks-gid"
    assert schema.required == (
        "фирма",
        "модель",
        "хват",
        "флекс",
        "загиб",
        "количество",
        "цена продажи",
    )
    assert schema.optional == ("цвет",)

    result = schema.parse_row(2, {**STICK_CELLS, "количество": "3", "цвет": ""})

    assert result == [
        ImportRow(
            category="Клюшки",
            brand="Bauer",
            model="Flylite",
            attributes={"Хват": "левый", "Цвет": "Стандарт", "Флекс": "77", "Загиб": "P92"},
            quantity=3,
            price=12990,
        )
    ]


def test_sticks_color_cell_splits_into_rows():
    result = SticksSchema("sticks-gid").parse_row(
        5,
        {**STICK_CELLS, "цвет": "4 белый, 5 бордовый"},
    )

    assert result == [
        ImportRow(
            category="Клюшки",
            brand="Bauer",
            model="Flylite",
            attributes={"Хват": "левый", "Цвет": "белый", "Флекс": "77", "Загиб": "P92"},
            quantity=4,
            price=12990,
        ),
        ImportRow(
            category="Клюшки",
            brand="Bauer",
            model="Flylite",
            attributes={"Хват": "левый", "Цвет": "бордовый", "Флекс": "77", "Загиб": "P92"},
            quantity=5,
            price=12990,
        ),
    ]


def test_sticks_color_overflow_returns_row_number():
    result = SticksSchema("sticks-gid").parse_row(
        15,
        {**STICK_CELLS, "количество": "4", "цвет": "4 белый, 5 бордовый"},
    )

    assert result == RowError(15, "в цвете 9 шт, в строке 4")


def test_gear_row_uses_sheet_category_and_color():
    schema = GearSchema("gear-gid")

    assert schema.section == "gear"
    assert schema.gid == "gear-gid"
    assert schema.required == (
        "категория",
        "фирма",
        "размер",
        "количество",
        "цена продажи",
    )
    assert schema.optional == ("модель", "цвет")

    result = schema.parse_row(
        4,
        {
            "категория": "Шлемы",
            "фирма": "Bauer",
            "модель": "Hyperlite",
            "размер": "M",
            "количество": "2",
            "цена продажи": "14000",
            "цвет": "синий",
        },
    )

    assert result == [
        ImportRow(
            category="Шлемы",
            brand="Bauer",
            model="Hyperlite",
            attributes={"Размер": "M", "Цвет": "синий"},
            quantity=2,
            price=14000,
        )
    ]


def test_canonical_category_aliases_and_plain_name():
    assert canonical_category("Шорты") == "Шорты"
    assert canonical_category("Трусы") == "Шорты"
    assert canonical_category("ТЕРМОБЕЛЬЁ") == "Термо"
    assert canonical_category("термобелье") == "Термо"
    assert canonical_category("Краги") == "Перчатки"
    assert canonical_category("Перчатки/Краги") == "Перчатки"
    assert canonical_category("  Щитки  ") == "Щитки"


def test_gear_alias_and_blank_model_become_standard():
    shorts = GearSchema("gear-gid").parse_row(
        2,
        {
            "категория": "Шорты",
            "фирма": "Bauer",
            "размер": "L",
            "количество": "1",
            "цена продажи": "5000",
        },
    )
    thermal = GearSchema("gear-gid").parse_row(
        3,
        {
            "категория": "ТЕРМОБЕЛЬЁ",
            "фирма": "CCM",
            "модель": "",
            "размер": "L",
            "количество": "4",
            "цена продажи": "2500",
        },
    )

    assert shorts == [
        ImportRow(
            category="Шорты",
            brand="Bauer",
            model="Стандарт",
            attributes={"Размер": "L", "Цвет": "Стандарт"},
            quantity=1,
            price=5000,
        )
    ]
    assert thermal == [
        ImportRow(
            category="Термо",
            brand="CCM",
            model="Стандарт",
            attributes={"Размер": "L", "Цвет": "Стандарт"},
            quantity=4,
            price=2500,
        )
    ]


def test_gear_blank_color_is_standard():
    result = GearSchema("gear-gid").parse_row(
        4,
        {
            "категория": "Коньки",
            "фирма": "Bauer",
            "модель": "X5",
            "размер": "9",
            "количество": "1",
            "цена продажи": "18000",
        },
    )

    assert result == [
        ImportRow(
            category="Коньки",
            brand="Bauer",
            model="X5",
            attributes={"Размер": "9", "Цвет": "Стандарт"},
            quantity=1,
            price=18000,
        )
    ]


def test_gear_foreign_system_category_is_row_error():
    schema = GearSchema("gear-gid")
    cells = {
        "фирма": "Bauer",
        "размер": "L",
        "количество": "1",
        "цена продажи": "1000",
    }

    assert schema.parse_row(4, {**cells, "категория": "Клюшки"}) == RowError(
        4, "категория «Клюшки» относится к другому разделу"
    )
    assert schema.parse_row(5, {**cells, "категория": "Аксессуары"}) == RowError(
        5, "категория «Аксессуары» относится к другому разделу"
    )
    assert schema.parse_row(6, {**cells, "категория": "Вратарские клюшки"}) == RowError(
        6, "категория «Вратарские клюшки» относится к другому разделу"
    )


def test_schema_owns_its_categories():
    sticks = SticksSchema("sticks-gid")
    gear = GearSchema("gear-gid")

    assert sticks.owns("Клюшки") is True
    assert sticks.owns("Вратарские клюшки") is False
    assert sticks.owns("Шлемы") is False

    assert gear.owns("Шлемы") is True
    assert gear.owns("Шорты") is True
    assert gear.owns("Гамаши") is True
    assert gear.owns("Клюшки") is False
    assert gear.owns("Аксессуары") is False
    assert gear.owns("Вратарские клюшки") is False

    accessories = AccessoriesSchema("accessories-gid")
    assert accessories.owns("Аксессуары") is True
    assert accessories.owns("Ленты") is True
    assert accessories.owns("Клюшки") is False
    assert accessories.owns("Вратарские клюшки") is False


def test_gear_empty_size_returns_row_number():
    result = GearSchema("gear-gid").parse_row(
        6,
        {
            "категория": "Шлемы",
            "фирма": "Bauer",
            "модель": "Hyperlite",
            "размер": " ",
            "количество": "2",
            "цена продажи": "14000",
        },
    )

    assert result == RowError(6, "пустой столбец «размер»")


def test_accessories_blank_color_is_standard():
    schema = AccessoriesSchema("accessories-gid")

    assert schema.section == "accessories"
    assert schema.gid == "accessories-gid"
    assert schema.required == (
        "категория",
        "фирма",
        "наименование",
        "количество",
        "цена продажи",
    )
    assert schema.optional == ("цвет",)

    result = schema.parse_row(
        2,
        {
            "категория": "Ленты",
            "фирма": "Howies",
            "наименование": "Белая лента",
            "цвет": "",
            "количество": "10",
            "цена продажи": "300",
        },
    )

    assert result == [
        ImportRow(
            category="Ленты",
            brand="Howies",
            model="Белая лента",
            attributes={"Цвет": "Стандарт"},
            quantity=10,
            price=300,
        )
    ]


def test_accessories_header_requires_category():
    schema = AccessoriesSchema("accessories-gid")
    required = {title: title for title in schema.required}
    optional = {title: title for title in schema.optional}
    text = "Фирма,Наименование,Цвет,Количество,Цена продажи\nHowies,Белая лента,,10,300\n"

    _mapping, rows, error = iter_sheet_rows(text, required, optional)

    assert error == "нет обязательного столбца: категория"
    assert rows == []


def test_accessories_foreign_system_category_is_row_error():
    schema = AccessoriesSchema("accessories-gid")
    cells = {
        "фирма": "Howies",
        "наименование": "Белая лента",
        "количество": "10",
        "цена продажи": "300",
    }

    assert schema.parse_row(4, {**cells, "категория": "Клюшки"}) == RowError(
        4, "категория «Клюшки» относится к другому разделу"
    )
    assert schema.parse_row(5, {**cells, "категория": "Вратарские клюшки"}) == RowError(
        5, "категория «Вратарские клюшки» относится к другому разделу"
    )


def test_accessories_bad_price_returns_row_number():
    result = AccessoriesSchema("accessories-gid").parse_row(
        9,
        {
            "категория": "Ленты",
            "фирма": "Howies",
            "наименование": "Белая лента",
            "количество": "10",
            "цена продажи": "бесплатно",
        },
    )

    assert result == RowError(9, "непонятная цена «бесплатно»")
