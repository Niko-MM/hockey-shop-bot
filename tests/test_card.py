"""Клавиатуры витрины."""

from urllib.parse import quote

from config import settings
from keyboards.callbacks import CatalogCB
from keyboards.catalog import confirm_keyboard, order_keyboard, seller_keyboard, step_keyboard
from services.catalog.steps import Option


def test_step_and_card_keyboards():
    """Шаг, оформление и назад пакуются в CatalogCB. Ключ поля с двоеточием тоже влезает в 64 байта."""
    markup = step_keyboard([Option(5, "Bauer · 2"), (7, "CCM · 1")], "brand")
    rows = markup.inline_keyboard
    assert [row[0].text for row in rows] == ["Bauer · 2", "CCM · 1", "« Назад"]
    assert rows[0][0].callback_data == CatalogCB(step="brand", value=5).pack()
    assert CatalogCB.unpack(rows[1][0].callback_data) == CatalogCB(step="brand", value=7)
    assert CatalogCB.unpack(rows[2][0].callback_data) == CatalogCB(step="back", value=0)

    attribute = step_keyboard([Option(4, "70 · 1")], "attr:12", back=False)
    packed = attribute.inline_keyboard[0][0].callback_data
    assert packed is not None
    assert CatalogCB.unpack(packed) == CatalogCB(step="attr:12", value=4)
    assert len(packed.encode()) < 64

    worst = CatalogCB(step="attr:999999999999", value=10**18).pack()
    assert len(worst.encode()) < 64
    assert CatalogCB.unpack(worst).step == "attr:999999999999"

    order = order_keyboard()
    assert [row[0].text for row in order.inline_keyboard] == ["Оформить заявку", "« Назад"]
    assert CatalogCB.unpack(order.inline_keyboard[0][0].callback_data).step == "checkout"
    confirm = confirm_keyboard()
    assert [row[0].text for row in confirm.inline_keyboard] == ["Подтвердить", "« Назад"]
    assert CatalogCB.unpack(confirm.inline_keyboard[0][0].callback_data).step == "confirm"


def test_seller_keyboard_opens_chat_with_text(monkeypatch):
    """Ник из настроек, текст брони уже в ссылке. Пустой ник — кнопки нет."""
    text = "Хочу шлем"
    monkeypatch.setattr(settings, "seller_chat", " @maxim ")
    markup = seller_keyboard(text)
    assert markup is not None
    button = markup.inline_keyboard[0][0]
    assert button.text == "Написать продавцу"
    assert button.url == f"https://t.me/maxim?text={quote(text)}"

    monkeypatch.setattr(settings, "seller_chat", "")
    assert seller_keyboard(text) is None
