"""Хелперы карточки б/у: цена, поля описания, склейка фото и текст сохранения."""

from decimal import Decimal

import pytest

from services.used_card import (
    ALBUM_LIMIT,
    DESCRIPTION_LIMIT,
    field_from_description,
    merge_photos,
    price_from_description,
    saved_card_text,
)

_TEMPLATE = (
    "Фирма:\n"
    "Загиб:\n"
    "Флекс:\n"
    "Длина:\n"
    "Город:\n"
    "Цена: 2500₽\n"
    "Зона ремонта:"
)


def test_album_and_description_limits():
    assert ALBUM_LIMIT == 10
    assert DESCRIPTION_LIMIT == 900


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Цена: 2500₽", Decimal(2500)),
        ("цена : 2 500 руб", Decimal(2500)),
        (_TEMPLATE, Decimal(2500)),
        ("Цена:", None),
        ("Цена: 0", None),
        ("Фирма: Bauer\nЗагиб: P92", None),
    ],
)
def test_price_from_description(text: str, expected: Decimal | None):
    assert price_from_description(text) == expected


@pytest.mark.parametrize(
    ("text", "name", "expected"),
    [
        ("Фирма: Bauer\nЦена: 1", "фирма", "Bauer"),
        ("Фирма:   ", "Фирма", None),
        ("Цена: 1", "фирма", None),
    ],
)
def test_field_from_description(text: str, name: str, expected: str | None):
    assert field_from_description(text, name) == expected


@pytest.mark.parametrize(
    ("existing", "new", "expected"),
    [
        (["a", "b"], ["b", "c"], ["a", "b", "c"]),
        (
            [f"e{i}" for i in range(9)],
            ["n1", "n2", "n3"],
            [f"e{i}" for i in range(9)] + ["n1"],
        ),
        (
            [f"e{i}" for i in range(10)],
            ["n1", "n2"],
            [f"e{i}" for i in range(10)],
        ),
        (["a", ""], ["", "b", "a"], ["a", "b"]),
    ],
)
def test_merge_photos(existing: list[str], new: list[str], expected: list[str]):
    assert merge_photos(existing, new) == expected


@pytest.mark.parametrize(
    ("description", "price", "expected"),
    [
        (
            "Фирма: CCM",
            Decimal(2500),
            (
                "✅ Клюшка #0012 добавлена в карусель\n"
                "\n"
                "Полевая · левый хват\n"
                "Фирма: CCM\n"
                "💰 Цена: 2 500 ₽\n"
                "📷 Фото: 3 шт."
            ),
        ),
        (
            "Загиб: P92",
            None,
            (
                "✅ Клюшка #0012 добавлена в карусель\n"
                "\n"
                "Полевая · левый хват\n"
                "💰 Цена: не указана\n"
                "📷 Фото: 3 шт."
            ),
        ),
    ],
)
def test_saved_card_text(description: str, price: Decimal | None, expected: str):
    assert (
        saved_card_text(
            stick_id=12,
            kind_label="Полевая",
            grip_label="Левый",
            description=description,
            price=price,
            photo_count=3,
        )
        == expected
    )
