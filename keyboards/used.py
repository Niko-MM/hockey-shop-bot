"""Клавиатуры формы б/у клюшки. Все колбэки — ShopCB, префикс shp.

action:
used_prev, used_next — соседнее фото на предпросмотре;
used_add_photos — добавить ещё фото с предпросмотра;
used_edit_text — изменить текст с предпросмотра;
used_no — отменить черновик;
used_ok — подтвердить и сохранить;
used_photos_done — закончить приём фото;
used_to_preview — назад к предпросмотру со шага текста;
used_more — добавить ещё б/у после сохранения;
uj — журнал б/у. Обрабатывается в handlers/used.py::open_used_journal.
"""

from __future__ import annotations

from aiogram.types import InlineKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder

from keyboards.callbacks import ShopCB


def used_preview_kb(*, several: bool, can_add_photos: bool) -> InlineKeyboardMarkup:
    """Предпросмотр: листание, докинуть фото, править текст, отменить или сохранить.

    Стрелки есть, только если фото больше одного. «Добавить ещё фото» — пока альбом
    не полон. «Отменить» слева, «Подтвердить» справа.
    """
    builder = InlineKeyboardBuilder()
    widths: list[int] = []
    if several:
        builder.button(text="‹ Фото", callback_data=ShopCB(action="used_prev").pack())
        builder.button(text="Фото ›", callback_data=ShopCB(action="used_next").pack())
        widths.append(2)
    if can_add_photos:
        builder.button(
            text="➕ Добавить ещё фото",
            callback_data=ShopCB(action="used_add_photos").pack(),
        )
        widths.append(1)
    builder.button(
        text="✏️ Изменить текст",
        callback_data=ShopCB(action="used_edit_text").pack(),
    )
    widths.append(1)
    builder.button(text="❌ Отменить", callback_data=ShopCB(action="used_no").pack())
    builder.button(text="✅ Подтвердить", callback_data=ShopCB(action="used_ok").pack())
    widths.append(2)
    builder.adjust(*widths)
    return builder.as_markup()


def used_photos_step_kb() -> InlineKeyboardMarkup:
    """Шаг фото: одна кнопка «Готово»."""
    builder = InlineKeyboardBuilder()
    builder.button(text="✅ Готово", callback_data=ShopCB(action="used_photos_done").pack())
    builder.adjust(1)
    return builder.as_markup()


def used_text_step_kb() -> InlineKeyboardMarkup:
    """Шаг текста: назад к уже собранному предпросмотру."""
    builder = InlineKeyboardBuilder()
    builder.button(
        text="⬅️ Назад к предпросмотру",
        callback_data=ShopCB(action="used_to_preview").pack(),
    )
    builder.adjust(1)
    return builder.as_markup()


def used_saved_kb() -> InlineKeyboardMarkup:
    """После сохранения: ещё одна клюшка или журнал. «Журнал б/у» — action uj."""
    builder = InlineKeyboardBuilder()
    builder.button(text="➕ Добавить ещё б/у", callback_data=ShopCB(action="used_more").pack())
    builder.button(text="📒 Журнал б/у", callback_data=ShopCB(action="uj").pack())
    builder.adjust(2)
    return builder.as_markup()
