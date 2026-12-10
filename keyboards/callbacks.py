from aiogram.filters.callback_data import CallbackData


class NavCB(CallbackData, prefix="nav"):
    to: str


class ShopCB(CallbackData, prefix="shp"):
    action: str
    item_id: int = 0


class OwnerCB(CallbackData, prefix="own"):
    action: str
    item_id: int = 0
    extra: str = ""
