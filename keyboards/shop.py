"""Кнопки персонала: б/у и бронь каталога. Витрина покупателя — в keyboards.catalog."""

from aiogram.types import InlineKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder

from keyboards.callbacks import ShopCB


def used_admin_keyboard(order_id: int) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(
        text="Продажа",
        callback_data=ShopCB(action="uo_sale", item_id=order_id).pack(),
    )
    builder.button(
        text="Отмена",
        callback_data=ShopCB(action="uo_cancel", item_id=order_id).pack(),
    )
    builder.adjust(2)
    return builder.as_markup()


def reservation_admin_keyboard(reservation_id: int) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(
        text="Продажа",
        callback_data=ShopCB(action="sale", item_id=reservation_id).pack(),
    )
    builder.button(
        text="Отмена",
        callback_data=ShopCB(action="cancel", item_id=reservation_id).pack(),
    )
    builder.adjust(2)
    return builder.as_markup()
