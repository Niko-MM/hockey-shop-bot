"""Карточка товара: текст, фото и переход сообщения. Клавиатуры витрины."""

from urllib.parse import quote

import pytest
from aiogram.exceptions import TelegramBadRequest
from aiogram.methods import SendMessage

from config import settings
from keyboards.callbacks import CatalogCB
from keyboards.catalog import confirm_keyboard, order_keyboard, seller_keyboard, step_keyboard
from services.catalog.card import CardPresenter, ProductCard
from services.catalog.selection import Selection
from services.catalog.steps import Option
from services.catalog.stock import StockItem


def _item(**overrides) -> StockItem:
    data = {
        "batch_id": 1,
        "category_id": 7,
        "category_name": "Шлемы",
        "brand_id": 1,
        "brand_name": "Bauer",
        "model_id": 3,
        "model_name": "Re-Akt",
        "photo_file_id": None,
        "values": {1: (10, "Размер", "M")},
        "free": 1,
        "price": 18000,
    }
    data.update(overrides)
    return StockItem(**data)


def test_card_lists_fields_price_and_quantity():
    """Фирма и модель, поля по порядку остатка, цена, количество, фото и текст продавцу."""
    item = _item(photo_file_id="AgAC_helm", values={1: (10, "Размер", "M"), 2: (11, "Цвет", "Чёрный")})
    card = ProductCard.from_items([item], Selection(section="gear", model_id=3, qty=1))

    assert card.photo_file_id == "AgAC_helm"
    assert card.text == (
        "Bauer · Re-Akt\n"
        "Размер: M\n"
        "Цвет: Чёрный\n"
        "18 000 ₽\n"
        "\n"
        "Количество: 1"
    )
    assert card.seller_text == (
        "Здравствуйте! Хочу забронировать 1 шт.\n"
        "\n"
        "Bauer · Re-Akt\n"
        "Размер: M\n"
        "Цвет: Чёрный\n"
        "18 000 ₽\n"
        "Количество: 1"
    )


def test_card_prices_only_selected_qty():
    """В сумму входит столько штук, сколько выбрано, и только с начала списка партий."""
    low = _item(batch_id=1, free=1, price=10000)
    high = _item(batch_id=2, free=1, price=15000)
    one = ProductCard.from_items([low, high], Selection(section="gear", qty=1))
    both = ProductCard.from_items([low, high], Selection(section="gear", qty=2))

    assert "10 000 ₽" in one.text
    assert "15 000 ₽" not in one.text
    assert "25 000 ₽" in both.text
    assert both.text.endswith("Количество: 2")
    assert both.seller_text.startswith("Здравствуйте! Хочу забронировать 2 шт.")


def test_card_skips_items_outside_selection():
    """Чужая модель не попадает ни в текст, ни в сумму, ни в фото."""
    chosen = _item(photo_file_id="AgAC_helm")
    other = _item(
        batch_id=2,
        model_id=9,
        model_name="Tacks",
        price=9000,
        photo_file_id="AgAC_other",
        values={1: (12, "Размер", "L")},
    )
    card = ProductCard.from_items(
        [other, chosen],
        Selection(section="gear", model_id=3, qty=1),
    )

    assert card.photo_file_id == "AgAC_helm"
    assert "Re-Akt" in card.text
    assert "Tacks" not in card.text
    assert "18 000 ₽" in card.text
    assert "9 000 ₽" not in card.text
    assert "Размер: M" in card.text


def test_empty_card_says_section_is_empty():
    """Нет подходящих партий — тот же текст, что у пустого шага, без фото и без текста продавцу."""
    card = ProductCard.from_items([], Selection(section="gear", qty=1))

    assert card.text == "Форма.\n\nПока нет."
    assert card.photo_file_id is None
    assert card.seller_text == ""


class _Photo:
    def __init__(self, file_id: str) -> None:
        self.file_id = file_id


class _Message:
    def __init__(self, photo: list | None = None) -> None:
        self.photo = photo or []
        self.calls: list[tuple] = []

    async def delete(self) -> None:
        self.calls.append(("delete",))

    async def answer(self, text, reply_markup=None) -> None:
        self.calls.append(("answer", text, reply_markup))

    async def answer_photo(self, photo, caption=None, reply_markup=None) -> None:
        self.calls.append(("answer_photo", photo, caption, reply_markup))

    async def edit_text(self, text, reply_markup=None) -> None:
        self.calls.append(("edit_text", text, reply_markup))

    async def edit_caption(self, caption=None, reply_markup=None) -> None:
        self.calls.append(("edit_caption", caption, reply_markup))

    async def edit_media(self, media, reply_markup=None) -> None:
        self.calls.append(("edit_media", media.media, media.caption, reply_markup))


class _Callback:
    def __init__(self, message: _Message | None) -> None:
        self.message = message
        self.answered = False

    async def answer(self) -> None:
        self.answered = True


@pytest.mark.asyncio
async def test_text_message_is_replaced_with_photo():
    """Было текстом, стало с фото — старое удаляется, фото уходит новым сообщением."""
    message = _Message()
    callback = _Callback(message)

    await CardPresenter().show(callback, "карточка", "kb", photo="AgAC")

    assert callback.answered
    assert message.calls == [("delete",), ("answer_photo", "AgAC", "карточка", "kb")]


@pytest.mark.asyncio
async def test_bad_photo_falls_back_to_text():
    """Битый file_id на answer_photo — тот же текст и кнопки уходят обычным сообщением."""

    class _BadPhoto(_Message):
        async def answer_photo(self, photo, caption=None, reply_markup=None) -> None:
            self.calls.append(("answer_photo", photo, caption, reply_markup))
            raise TelegramBadRequest(
                method=SendMessage(chat_id=1, text=caption or ""),
                message="Bad Request: wrong file identifier specified",
            )

    message = _BadPhoto()
    callback = _Callback(message)

    await CardPresenter().show(callback, "карточка", "kb", photo="AgAC")

    assert message.calls == [
        ("delete",),
        ("answer_photo", "AgAC", "карточка", "kb"),
        ("delete",),
        ("answer", "карточка", "kb"),
    ]


@pytest.mark.asyncio
async def test_unchanged_photo_caption_is_left_alone():
    """«message is not modified» на подписи фото не сбрасывает карточку в текст."""

    class _SameCaption(_Message):
        async def edit_caption(self, caption=None, reply_markup=None) -> None:
            self.calls.append(("edit_caption", caption, reply_markup))
            raise TelegramBadRequest(
                method=SendMessage(chat_id=1, text=caption or ""),
                message="Bad Request: message is not modified",
            )

    message = _SameCaption([_Photo("AgAC")])
    callback = _Callback(message)

    await CardPresenter().show(callback, "ещё", "kb", photo="AgAC")

    assert message.calls == [("edit_caption", "ещё", "kb")]


@pytest.mark.asyncio
async def test_same_photo_edits_caption():
    """То же фото модели — меняется подпись, кадр не переотправляется."""
    message = _Message([_Photo("AgAC")])
    callback = _Callback(message)

    await CardPresenter().show(callback, "ещё", "kb", photo="AgAC")

    assert message.calls == [("edit_caption", "ещё", "kb")]


@pytest.mark.asyncio
async def test_other_photo_edits_media():
    """Другая модель — edit_media с новым file_id и той же подписью."""
    message = _Message([_Photo("old")])
    callback = _Callback(message)

    await CardPresenter().show(callback, "новая", "kb", photo="new")

    assert message.calls == [("edit_media", "new", "новая", "kb")]


@pytest.mark.asyncio
async def test_photo_message_is_replaced_with_text():
    """С фото вернулись к вопросу — старое удаляется, остаётся текст."""
    message = _Message([_Photo("old")])
    callback = _Callback(message)

    await CardPresenter().show(callback, "вопрос", "kb")

    assert message.calls == [("delete",), ("answer", "вопрос", "kb")]


@pytest.mark.asyncio
async def test_text_message_is_edited_in_place():
    """Текст без фото остаётся правкой того же сообщения."""
    message = _Message()
    callback = _Callback(message)

    await CardPresenter().show(callback, "вопрос", "kb")

    assert message.calls == [("edit_text", "вопрос", "kb")]


@pytest.mark.asyncio
async def test_missing_message_only_answers_callback():
    """Сообщения у колбэка нет — спиннер снимается, отправлять некуда."""
    callback = _Callback(None)

    await CardPresenter().show(callback, "вопрос", None, photo="AgAC")

    assert callback.answered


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
