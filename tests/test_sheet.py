from decimal import Decimal

import pytest

from utils.sheet import csv_export_url, map_headers, parse_price

STICKS_REQUIRED = {
    "фирма": "brand",
    "модель": "model",
    "хват": "grip",
    "флекс": "flex",
    "загиб": "curve",
    "количество": "qty",
    "цена продажи": "price",
}
STICKS_OPTIONAL = {"цвет": "color"}


def test_map_headers_ignores_extra_columns():
    header = [
        "Артикул",
        "Фирма",
        "Модель",
        "Хват",
        "Флекс",
        "Загиб",
        "Количество",
        "Цена продажи",
        "Комментарий",
    ]

    mapping = map_headers(header, STICKS_REQUIRED, STICKS_OPTIONAL)

    assert mapping == {
        "brand": 1,
        "model": 2,
        "grip": 3,
        "flex": 4,
        "curve": 5,
        "qty": 6,
        "price": 7,
    }


def test_map_headers_missing_required_column():
    header = ["Фирма", "Модель", "Хват", "Флекс", "Загиб", "Количество"]

    with pytest.raises(ValueError, match="нет обязательного столбца: цена продажи"):
        map_headers(header, STICKS_REQUIRED, STICKS_OPTIONAL)


def test_parse_price_with_spaces_and_ruble_sign():
    assert parse_price("12 990 ₽") == Decimal("12990")


def test_csv_export_url_uses_explicit_gid():
    url = "https://docs.google.com/spreadsheets/d/abcXYZ_1/edit?gid=111#gid=111"

    export = csv_export_url(url, "222")

    assert export == "https://docs.google.com/spreadsheets/d/abcXYZ_1/export?format=csv&gid=222"
