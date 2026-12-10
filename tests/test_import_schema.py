from services.import_schema import (
    AccessoriesSchema,
    GearSchema,
    ImportRow,
    RowError,
    SticksSchema,
)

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
        "модель",
        "размер",
        "количество",
        "цена продажи",
    )
    assert schema.optional == ("цвет",)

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


def test_gear_without_color_keeps_only_size():
    result = GearSchema("gear-gid").parse_row(
        4,
        {
            "категория": "Шлемы",
            "фирма": "Bauer",
            "модель": "Hyperlite",
            "размер": "M",
            "количество": "2",
            "цена продажи": "14000",
        },
    )

    assert result == [
        ImportRow(
            category="Шлемы",
            brand="Bauer",
            model="Hyperlite",
            attributes={"Размер": "M"},
            quantity=2,
            price=14000,
        )
    ]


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


def test_accessories_name_becomes_model():
    schema = AccessoriesSchema("accessories-gid")

    assert schema.section == "accessories"
    assert schema.gid == "accessories-gid"
    assert schema.required == ("фирма", "наименование", "количество", "цена продажи")
    assert schema.optional == ()

    result = schema.parse_row(
        3,
        {
            "фирма": "CCM",
            "наименование": "Лента",
            "количество": "10",
            "цена продажи": "500",
        },
    )

    assert result == [
        ImportRow(
            category="Аксессуары",
            brand="CCM",
            model="Лента",
            attributes={},
            quantity=10,
            price=500,
        )
    ]


def test_accessories_bad_price_returns_row_number():
    result = AccessoriesSchema("accessories-gid").parse_row(
        9,
        {
            "фирма": "CCM",
            "наименование": "Лента",
            "количество": "10",
            "цена продажи": "бесплатно",
        },
    )

    assert result == RowError(9, "непонятная цена «бесплатно»")
