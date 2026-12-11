"""Кнопки витрины: вопрос, карточка товара, ссылка продавцу."""

from urllib.parse import quote

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder

from config import settings
from keyboards.callbacks import CatalogCB


def step_keyboard(options, step_key: str, back: bool = True) -> InlineKeyboardMarkup:
    """Кнопки одного вопроса. options — Option или пары (id, подпись).

    Нажатие несёт step_key и id варианта. «Назад» — шаг back.
    """
    builder = InlineKeyboardBuilder()
    for option in options:
        option_id, title = _option(option)
        builder.button(
            text=title,
            callback_data=CatalogCB(step=step_key, value=option_id).pack(),
        )
    if back:
        builder.button(text="« Назад", callback_data=CatalogCB(step="back").pack())
    builder.adjust(1)
    return builder.as_markup()


def card_keyboard(can_reserve: bool = True) -> InlineKeyboardMarkup:
    """Карточка. «Забронировать» — шаг reserve, «Назад» — шаг back."""
    builder = InlineKeyboardBuilder()
    if can_reserve:
        builder.button(
            text="Забронировать",
            callback_data=CatalogCB(step="reserve").pack(),
        )
    builder.button(text="« Назад", callback_data=CatalogCB(step="back").pack())
    builder.adjust(1)
    return builder.as_markup()


def order_keyboard() -> InlineKeyboardMarkup:
    """«Оформить заявку» — шаг checkout, «Назад» — шаг back."""
    builder = InlineKeyboardBuilder()
    builder.button(
        text="Оформить заявку",
        callback_data=CatalogCB(step="checkout").pack(),
    )
    builder.button(text="« Назад", callback_data=CatalogCB(step="back").pack())
    builder.adjust(1)
    return builder.as_markup()


def confirm_keyboard() -> InlineKeyboardMarkup:
    """«Подтвердить» — шаг confirm, «Назад» — шаг back."""
    builder = InlineKeyboardBuilder()
    builder.button(
        text="Подтвердить",
        callback_data=CatalogCB(step="confirm").pack(),
    )
    builder.button(text="« Назад", callback_data=CatalogCB(step="back").pack())
    builder.adjust(1)
    return builder.as_markup()


def seller_keyboard(text: str) -> InlineKeyboardMarkup | None:
    """Кнопка в чат продавца с уже подставленным текстом брони.

    Ник не задан — кнопки нет.
    """
    nick = settings.seller_chat.strip().lstrip("@")
    if not nick:
        return None
    url = f"https://t.me/{nick}?text={quote(text)}"
    return InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="Написать продавцу", url=url)]]
    )


def _option(option) -> tuple[int, str]:
    if isinstance(option, tuple):
        return int(option[0]), str(option[1])
    return int(option.id), str(option.title)
