from aiogram.types import InlineKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder

from keyboards.callbacks import ShopCB


def service_menu() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="Журнал б/у", callback_data=ShopCB(action="uj").pack())
    builder.adjust(1)
    return builder.as_markup()
