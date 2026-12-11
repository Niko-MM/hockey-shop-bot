"""Кнопки персонала: б/у и бронь каталога. Витрина покупателя — в keyboards.catalog."""

from aiogram.types import InlineKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder

from keyboards.callbacks import ShopCB


def _orders_back(builder: InlineKeyboardBuilder, back: bool) -> None:
    """Второй ряд «« Заявки» только у карточки, открытой из списка."""
    if not back:
        builder.adjust(2)
        return
    builder.button(
        text="« Заявки",
        callback_data=ShopCB(action="orders").pack(),
    )
    builder.adjust(2, 1)


def used_admin_keyboard(order_id: int, back: bool = False) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(
        text="Продажа",
        callback_data=ShopCB(action="uo_sale", item_id=order_id).pack(),
    )
    builder.button(
        text="Отмена",
        callback_data=ShopCB(action="uo_cancel", item_id=order_id).pack(),
    )
    _orders_back(builder, back)
    return builder.as_markup()


def reservation_admin_keyboard(
    reservation_id: int, back: bool = False
) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(
        text="Продажа",
        callback_data=ShopCB(action="sale", item_id=reservation_id).pack(),
    )
    builder.button(
        text="Отмена",
        callback_data=ShopCB(action="cancel", item_id=reservation_id).pack(),
    )
    _orders_back(builder, back)
    return builder.as_markup()
