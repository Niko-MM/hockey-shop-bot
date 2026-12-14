"""Имена витрины: «Стандарт» и пустые значения скрыты."""

import pytest

from services.catalog.display import display_name, is_standard, join_visible


@pytest.mark.parametrize("value", ["Стандарт", "стандарт", " Standard ", "", None, "   "])
def test_placeholder_is_hidden(value: str | None):
    """«Стандарт», пустая строка, пробелы и None не показываются."""
    assert is_standard(value) is True
    assert display_name(value) == ""


def test_real_name_stays():
    """Обычное имя остаётся, пробелы по краям снимаются."""
    assert is_standard("Bauer") is False
    assert display_name("Bauer") == "Bauer"
    assert display_name("  Bauer ") == "Bauer"


def test_fallback_replaces_placeholder():
    """Служебное значение заменяется на fallback, настоящее имя — нет."""
    assert display_name("Стандарт", fallback="Без названия") == "Без названия"
    assert display_name(None, "Базовый") == "Базовый"
    assert display_name("Bauer", fallback="Без названия") == "Bauer"


def test_join_visible_skips_placeholders():
    """В склейке остаются только видимые части."""
    assert join_visible(["Перчатки", "Стандарт", "FLYLITE"]) == "Перчатки · FLYLITE"
    assert join_visible(["Стандарт"]) == ""
