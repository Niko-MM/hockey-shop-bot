from aiogram.types import KeyboardButton, ReplyKeyboardMarkup

BTN_SALE = "Продажа"
BTN_INCOME = "Поступление"
BTN_STOCK = "В наличии"
BTN_SERVICE = "Сервис"
BTN_AS_BUYER = "Как покупатель"
BTN_STICKS = "Клюшки"
BTN_GEAR = "Форма"
BTN_ACCESSORIES = "Аксессуары"


def main_menu() -> ReplyKeyboardMarkup:
    keyboard = [
        [KeyboardButton(text=BTN_SALE), KeyboardButton(text=BTN_INCOME)],
        [KeyboardButton(text=BTN_STOCK), KeyboardButton(text=BTN_SERVICE)],
        [KeyboardButton(text=BTN_AS_BUYER)],
    ]
    return ReplyKeyboardMarkup(keyboard=keyboard, resize_keyboard=True)


def buyer_menu() -> ReplyKeyboardMarkup:
    keyboard = [
        [KeyboardButton(text=BTN_STICKS)],
        [KeyboardButton(text=BTN_GEAR), KeyboardButton(text=BTN_ACCESSORIES)],
    ]
    return ReplyKeyboardMarkup(keyboard=keyboard, resize_keyboard=True)
