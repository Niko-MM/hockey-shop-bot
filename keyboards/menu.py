from aiogram.types import KeyboardButton, ReplyKeyboardMarkup

SWITCH_TEXT = "\u2060"

BTN_SALE = "Продажа"
BTN_INCOME = "Поступление"
BTN_STOCK = "В наличии"
BTN_SERVICE = "Сервис"
BTN_USED_JOURNAL = "Журнал б/у"
BTN_ORDERS = "Заявки"
BTN_AS_BUYER = "Как покупатель"
BTN_STICKS = "Клюшки"
BTN_GEAR = "Форма"
BTN_ACCESSORIES = "Аксессуары"
BTN_REPAIRED = "Ремонтные"
BTN_KIND_PLAYER = "Полевая"
BTN_KIND_GOALIE = "Вратарская"
BTN_GRIP_LEFT = "Левый"
BTN_GRIP_RIGHT = "Правый"
BTN_DECK_EXIT = "Выйти"
BTN_DECK_RESERVE = "Забронировать"
BTN_DECK_YES = "Подтвердить"
BTN_DECK_BACK = "Отмена"
BTN_DECK_PREV = "‹"
BTN_DECK_NEXT = "›"


def main_menu() -> ReplyKeyboardMarkup:
    keyboard = [
        [KeyboardButton(text=BTN_INCOME), KeyboardButton(text=BTN_SERVICE)],
        [KeyboardButton(text=BTN_ORDERS)],
    ]
    return ReplyKeyboardMarkup(keyboard=keyboard, resize_keyboard=True)


def repaired_kind_menu() -> ReplyKeyboardMarkup:
    keyboard = [[KeyboardButton(text=BTN_KIND_PLAYER), KeyboardButton(text=BTN_KIND_GOALIE)]]
    return ReplyKeyboardMarkup(keyboard=keyboard, resize_keyboard=True)


def repaired_grip_menu() -> ReplyKeyboardMarkup:
    keyboard = [[KeyboardButton(text=BTN_GRIP_LEFT), KeyboardButton(text=BTN_GRIP_RIGHT)]]
    return ReplyKeyboardMarkup(keyboard=keyboard, resize_keyboard=True)


def repaired_confirm_menu() -> ReplyKeyboardMarkup:
    keyboard = [[KeyboardButton(text=BTN_DECK_YES), KeyboardButton(text=BTN_DECK_BACK)]]
    return ReplyKeyboardMarkup(keyboard=keyboard, resize_keyboard=True)


def repaired_deck_menu() -> ReplyKeyboardMarkup:
    keyboard = [
        [KeyboardButton(text=BTN_DECK_EXIT), KeyboardButton(text=BTN_DECK_RESERVE)],
        [KeyboardButton(text=BTN_DECK_PREV), KeyboardButton(text=BTN_DECK_NEXT)],
    ]
    return ReplyKeyboardMarkup(keyboard=keyboard, resize_keyboard=True)


def buyer_menu() -> ReplyKeyboardMarkup:
    keyboard = [
        [KeyboardButton(text=BTN_STICKS), KeyboardButton(text=BTN_REPAIRED)],
        [KeyboardButton(text=BTN_GEAR), KeyboardButton(text=BTN_ACCESSORIES)],
    ]
    return ReplyKeyboardMarkup(keyboard=keyboard, resize_keyboard=True)
