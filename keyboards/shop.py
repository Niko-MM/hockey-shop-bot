from aiogram.types import InlineKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder

from keyboards.callbacks import ShopCB


def shop_keyboard(
    items: list[tuple[int, str]],
    action: str,
    *,
    back: bool = False,
    reserve: bool = False,
) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for item_id, title in items:
        builder.button(
            text=title,
            callback_data=ShopCB(action=action, item_id=item_id).pack(),
        )
    if reserve:
        builder.button(text="Забронировать", callback_data=ShopCB(action="reserve").pack())
    if back:
        builder.button(text="« Назад", callback_data=ShopCB(action="back").pack())
    builder.adjust(1)
    return builder.as_markup()


GOALIE_BRANDS = ((1, "Bauer"), (2, "CCM"))


def stick_brand_keyboard(brands: list[tuple[int, str]]) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for item_id, title in brands:
        builder.button(
            text=title,
            callback_data=ShopCB(action="brand", item_id=item_id).pack(),
        )
    builder.button(
        text="Вратарские клюшки",
        callback_data=ShopCB(action="noop").pack(),
    )
    for item_id, title in GOALIE_BRANDS:
        builder.button(
            text=title,
            callback_data=ShopCB(action="goalie", item_id=item_id).pack(),
        )
    builder.adjust(1)
    return builder.as_markup()


def used_admin_keyboard(stick_id: int) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(
        text="Продажа",
        callback_data=ShopCB(action="used_sale", item_id=stick_id).pack(),
    )
    builder.button(
        text="Отмена",
        callback_data=ShopCB(action="used_cancel", item_id=stick_id).pack(),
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


def gear_keyboard(items: list[tuple[int, str]]) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for item_id, title in items:
        builder.button(
            text=title,
            callback_data=ShopCB(action="gcat", item_id=item_id).pack(),
        )
    builder.adjust(2)
    return builder.as_markup()


def gear_step_keyboard(
    items: list[tuple[int, str]],
    action: str,
    *,
    back: bool = False,
    reserve: bool = False,
) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for item_id, title in items:
        builder.button(
            text=title,
            callback_data=ShopCB(action=action, item_id=item_id).pack(),
        )
    if reserve:
        builder.button(text="Забронировать", callback_data=ShopCB(action="reserve").pack())
    if back:
        builder.button(text="« Назад", callback_data=ShopCB(action="gback").pack())
    builder.adjust(1)
    return builder.as_markup()
