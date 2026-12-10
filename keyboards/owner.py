"""Инлайн-клавиатуры кабинета владельца. Все колбэки — OwnerCB.

action:
menu — «« Кабинет» и «Отмена» импорта;
admins, import, categories, photos — пункты кабинета (подпись строки шлёт тот же action);
adm_del (item_id = telegram_id), adm_add — админы;
sheet (extra = sticks | gear | accessories) — лист импорта;
apply — применить импорт;
cat_hide, cat_show, cat_del (item_id = id категории);
photo (item_id = id модели).
"""

from __future__ import annotations

from collections.abc import Sequence

from aiogram.types import InlineKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder

from keyboards.callbacks import OwnerCB

_BACK = "« Кабинет"
_BUTTON_LIMIT = 64

# extra листа совпадает с Category.section.
_SHEETS = (
    ("sticks", "Клюшки"),
    ("gear", "Форма"),
    ("accessories", "Аксессуары"),
)


def _clip(text: str) -> str:
    """Текст кнопки Telegram — не длиннее 64 символов."""
    label = text.strip() or "—"
    if len(label) <= _BUTTON_LIMIT:
        return label
    return label[: _BUTTON_LIMIT - 1] + "…"


def _back(builder: InlineKeyboardBuilder) -> None:
    builder.button(text=_BACK, callback_data=OwnerCB(action="menu").pack())


def cabinet_menu() -> InlineKeyboardMarkup:
    """Корень кабинета: админы, импорт, категории, фото моделей."""
    builder = InlineKeyboardBuilder()
    builder.button(text="Админы", callback_data=OwnerCB(action="admins").pack())
    builder.button(text="Импорт", callback_data=OwnerCB(action="import").pack())
    builder.button(text="Категории", callback_data=OwnerCB(action="categories").pack())
    builder.button(text="Фото моделей", callback_data=OwnerCB(action="photos").pack())
    builder.adjust(1)
    return builder.as_markup()


def admins_keyboard(rows: Sequence[tuple[int, str]]) -> InlineKeyboardMarkup:
    """Строка — (telegram_id, подпись). У каждой подписи кнопка «Удалить»."""
    builder = InlineKeyboardBuilder()
    for telegram_id, label in rows:
        builder.button(
            text=_clip(label),
            callback_data=OwnerCB(action="admins", item_id=telegram_id).pack(),
        )
        builder.button(
            text="Удалить",
            callback_data=OwnerCB(action="adm_del", item_id=telegram_id).pack(),
        )
    builder.button(text="Добавить админа", callback_data=OwnerCB(action="adm_add").pack())
    _back(builder)
    builder.adjust(*([2] * len(rows)), 1, 1)
    return builder.as_markup()


def import_sections_keyboard() -> InlineKeyboardMarkup:
    """Выбор листа. Ключ листа лежит в OwnerCB.extra."""
    builder = InlineKeyboardBuilder()
    for key, title in _SHEETS:
        builder.button(
            text=title,
            callback_data=OwnerCB(action="sheet", extra=key).pack(),
        )
    _back(builder)
    builder.adjust(1)
    return builder.as_markup()


def import_confirm_keyboard() -> InlineKeyboardMarkup:
    """«Применить» подтверждает импорт, «Отмена» возвращает в кабинет."""
    builder = InlineKeyboardBuilder()
    builder.button(text="Применить", callback_data=OwnerCB(action="apply").pack())
    builder.button(text="Отмена", callback_data=OwnerCB(action="menu").pack())
    builder.adjust(2)
    return builder.as_markup()


def categories_keyboard(rows: Sequence[tuple[int, str, bool]]) -> InlineKeyboardMarkup:
    """Строка — (category_id, имя, скрыта). Видимая: «видна» и «Скрыть», скрытая: «скрыта» и «Показать»."""
    builder = InlineKeyboardBuilder()
    for category_id, name, hidden in rows:
        mark = "скрыта" if hidden else "видна"
        builder.button(
            text=_clip(f"{name} · {mark}"),
            callback_data=OwnerCB(action="categories", item_id=category_id).pack(),
        )
        if hidden:
            builder.button(
                text="Показать",
                callback_data=OwnerCB(action="cat_show", item_id=category_id).pack(),
            )
        else:
            builder.button(
                text="Скрыть",
                callback_data=OwnerCB(action="cat_hide", item_id=category_id).pack(),
            )
        builder.button(
            text="Удалить",
            callback_data=OwnerCB(action="cat_del", item_id=category_id).pack(),
        )
    _back(builder)
    builder.adjust(*([1, 2] * len(rows)), 1)
    return builder.as_markup()


def photo_models_keyboard(rows: Sequence[tuple[int, str, bool]]) -> InlineKeyboardMarkup:
    """Строка — (model_id, подпись, есть фото). ✓ только у моделей с уже привязанным фото."""
    builder = InlineKeyboardBuilder()
    for model_id, label, has_photo in rows:
        title = f"✓ {label}" if has_photo else label
        builder.button(
            text=_clip(title),
            callback_data=OwnerCB(action="photo", item_id=model_id).pack(),
        )
    _back(builder)
    builder.adjust(1)
    return builder.as_markup()
