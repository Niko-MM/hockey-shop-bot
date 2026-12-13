"""Клавиатуры формы б/у: ряды кнопок и action из ShopCB."""

import pytest
from aiogram.types import InlineKeyboardMarkup

from keyboards.callbacks import ShopCB
from keyboards.used import (
    used_photos_step_kb,
    used_preview_kb,
    used_saved_kb,
    used_text_step_kb,
)

_EDIT = ("✏️ Изменить текст", "used_edit_text")
_CONFIRM = [("❌ Отменить", "used_no"), ("✅ Подтвердить", "used_ok")]
_ARROWS = [("‹ Фото", "used_prev"), ("Фото ›", "used_next")]
_ADD_PHOTOS = [("➕ Добавить ещё фото", "used_add_photos")]


def rows(markup: InlineKeyboardMarkup) -> list[list[tuple[str, str]]]:
    """Текст кнопки и action: ShopCB.unpack(button.callback_data).action."""
    return [
        [(button.text, ShopCB.unpack(button.callback_data).action) for button in row]
        for row in markup.inline_keyboard
    ]


def test_preview_several_and_can_add_photos():
    assert rows(used_preview_kb(several=True, can_add_photos=True)) == [
        _ARROWS,
        _ADD_PHOTOS,
        [_EDIT],
        _CONFIRM,
    ]


def test_preview_single_photo_album_full():
    assert rows(used_preview_kb(several=False, can_add_photos=False)) == [
        [_EDIT],
        _CONFIRM,
    ]


@pytest.mark.parametrize(
    ("several", "can_add_photos", "expected"),
    [
        (True, False, [_ARROWS, [_EDIT], _CONFIRM]),
        (False, True, [_ADD_PHOTOS, [_EDIT], _CONFIRM]),
    ],
)
def test_preview_partial_rows(several: bool, can_add_photos: bool, expected: list):
    assert rows(used_preview_kb(several=several, can_add_photos=can_add_photos)) == expected


@pytest.mark.parametrize("several", [True, False])
@pytest.mark.parametrize("can_add_photos", [True, False])
def test_preview_last_row_is_cancel_then_confirm(several: bool, can_add_photos: bool):
    last = rows(used_preview_kb(several=several, can_add_photos=can_add_photos))[-1]
    assert [action for _, action in last] == ["used_no", "used_ok"]


def test_photos_step_kb():
    assert rows(used_photos_step_kb()) == [[("✅ Готово", "used_photos_done")]]


def test_text_step_kb():
    assert rows(used_text_step_kb()) == [[("⬅️ Назад к предпросмотру", "used_to_preview")]]


def test_saved_kb():
    assert rows(used_saved_kb()) == [
        [("➕ Добавить ещё б/у", "used_more"), ("📒 Журнал б/у", "uj")],
    ]
