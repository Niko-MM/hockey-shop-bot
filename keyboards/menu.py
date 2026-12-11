from aiogram.types import KeyboardButton, ReplyKeyboardMarkup

from utils.access import Role

SWITCH_TEXT = "\u2060"

BTN_SALE = "Продажа"
BTN_ADD_USED = "Добавить б/у"
BTN_INCOME = BTN_ADD_USED
BTN_CABINET = "Кабинет"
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


def staff_menu() -> ReplyKeyboardMarkup:
    keyboard = [
        [KeyboardButton(text=BTN_ADD_USED), KeyboardButton(text=BTN_ORDERS)],
        [KeyboardButton(text=BTN_SERVICE), KeyboardButton(text=BTN_AS_BUYER)],
    ]
    return ReplyKeyboardMarkup(keyboard=keyboard, resize_keyboard=True)


def owner_menu() -> ReplyKeyboardMarkup:
    keyboard = [[KeyboardButton(text=BTN_CABINET)], *staff_menu().keyboard]
    return ReplyKeyboardMarkup(keyboard=keyboard, resize_keyboard=True)


def main_menu() -> ReplyKeyboardMarkup:
    return staff_menu()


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


def menu_for(role: Role) -> ReplyKeyboardMarkup:
    if role is Role.OWNER:
        return owner_menu()
    if role is Role.ADMIN:
        return staff_menu()
    return buyer_menu()
