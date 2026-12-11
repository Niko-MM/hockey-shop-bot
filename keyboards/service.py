from aiogram.types import InlineKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder

from keyboards.callbacks import ShopCB


def service_menu() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="Журнал б/у", callback_data=ShopCB(action="uj").pack())
    builder.button(
        text="Списать по номеру",
        callback_data=ShopCB(action="woff").pack(),
    )
    builder.adjust(2)
    return builder.as_markup()


def writeoff_confirm_keyboard(kind: str, key: int) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(
        text="✅ Списать",
        callback_data=ShopCB(action=f"wo_{kind}", item_id=key).pack(),
    )
    builder.button(text="❌ Отмена", callback_data=ShopCB(action="wo_no").pack())
    builder.adjust(2)
    return builder.as_markup()
