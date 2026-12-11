"""Раскладка reply-меню админа и владельца."""

from aiogram.types import ReplyKeyboardMarkup

from keyboards.menu import owner_menu, staff_menu


def _row_texts(markup: ReplyKeyboardMarkup) -> list[list[str]]:
    return [[button.text for button in row] for row in markup.keyboard]


def test_staff_menu_layout():
    assert _row_texts(staff_menu()) == [["Сервис", "Добавить б/у"], ["Заявки"]]


def test_owner_menu_layout():
    assert _row_texts(owner_menu()) == [
        ["Кабинет"],
        ["Сервис", "Добавить б/у"],
        ["Заявки"],
    ]
