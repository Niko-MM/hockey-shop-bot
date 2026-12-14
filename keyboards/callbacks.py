from aiogram.filters.callback_data import CallbackData


class ShopCB(CallbackData, prefix="shp"):
    action: str
    item_id: int = 0


class OwnerCB(CallbackData, prefix="own"):
    action: str
    item_id: int = 0
    extra: str = ""


# «|», не «:»: ключ поля выглядит как «attr:<id>», а двоеточие уже делит колбэк.
class CatalogCB(CallbackData, prefix="cat", sep="|"):
    step: str
    value: int = 0


# Колбэк карточки-конфигуратора. v — версия отрисовки: двойной тап по старой клавиатуре не применяется.
class CfgCB(CallbackData, prefix="cfg", sep="|"):
    action: str  # attr | inc | dec | buy | back | noop
    attr: int = 0
    value: int = 0
    v: int = 0
