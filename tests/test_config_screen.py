"""Показ карточки: правка текста, смена кадра и замена сообщения."""

import pytest
from aiogram.exceptions import TelegramBadRequest
from aiogram.methods import (
    DeleteMessage,
    EditMessageCaption,
    EditMessageMedia,
    EditMessageText,
    SendMessage,
    SendPhoto,
)
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from catalog_kit import RecordingBot, photo_message, text_message
from services.catalog.config_screen import ConfigScreen, Shown

pytestmark = pytest.mark.asyncio

# RecordingBot нумерует исходящие сообщения с 1000.
_SENT_ID = 1000


def _markup() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="Ок", callback_data="ok")]]
    )


def _bad(text: str) -> TelegramBadRequest:
    return TelegramBadRequest(method=SendMessage(chat_id=7, text="ошибка"), message=text)


def _kinds(bot: RecordingBot) -> list[type]:
    return [type(call) for call in bot.calls]


async def test_send_without_photo_sends_text():
    """Без фото уходит обычное сообщение, Shown.photo пустой."""
    bot = RecordingBot()
    markup = _markup()

    shown = await ConfigScreen().send(bot, 7, "карточка", None, markup)

    assert shown == Shown(_SENT_ID, None)
    assert _kinds(bot) == [SendMessage]
    sent = bot.of(SendMessage)[0]
    assert sent.chat_id == 7
    assert sent.text == "карточка"
    assert sent.reply_markup == markup
    assert sent.parse_mode != "HTML"


async def test_send_photo_uses_caption():
    """Фото уходит с подписью. В Shown — тот file_id, который поставили."""
    bot = RecordingBot()
    markup = _markup()

    shown = await ConfigScreen().send(bot, 7, "карточка", "AgAC", markup)

    assert shown == Shown(_SENT_ID, "AgAC")
    assert _kinds(bot) == [SendPhoto]
    sent = bot.of(SendPhoto)[0]
    assert sent.chat_id == 7
    assert sent.photo == "AgAC"
    assert sent.caption == "карточка"
    assert sent.reply_markup == markup
    assert sent.parse_mode != "HTML"


async def test_send_bad_photo_falls_back_to_text():
    """Битый file_id на send_photo — тот же текст обычным сообщением."""
    bot = RecordingBot()
    bot.fail(SendPhoto, _bad("Bad Request: wrong file identifier specified"))
    markup = _markup()

    shown = await ConfigScreen().send(bot, 7, "карточка", "broken", markup)

    assert shown == Shown(_SENT_ID, None)
    assert _kinds(bot) == [SendPhoto, SendMessage]
    sent = bot.of(SendMessage)[0]
    assert sent.text == "карточка"
    assert sent.chat_id == 7
    assert sent.reply_markup == markup


async def test_text_message_is_edited_in_place():
    """Текстовая карточка без нового фото правится на месте."""
    bot = RecordingBot()
    message = text_message(bot, "было", message_id=15)
    markup = _markup()

    shown = await ConfigScreen().show(message, "стало", None, markup, None)

    assert shown == Shown(15, None)
    assert _kinds(bot) == [EditMessageText]
    edited = bot.of(EditMessageText)[0]
    assert edited.message_id == 15
    assert edited.chat_id == 7
    assert edited.text == "стало"
    assert edited.reply_markup == markup
    assert edited.parse_mode != "HTML"


async def test_same_frame_edits_caption():
    """Тот же кадр, что передан снаружи, меняет подпись.

    file_id в message.photo другой: Telegram его подменяет, сравнивать с ним нельзя.
    """
    bot = RecordingBot()
    message = photo_message(bot, "telegram-id", "было", message_id=21)
    markup = _markup()

    shown = await ConfigScreen().show(message, "стало", "frame", markup, "frame")

    assert shown == Shown(21, "frame")
    assert _kinds(bot) == [EditMessageCaption]
    edited = bot.of(EditMessageCaption)[0]
    assert edited.message_id == 21
    assert edited.caption == "стало"
    assert edited.reply_markup == markup
    assert edited.parse_mode != "HTML"


async def test_other_frame_edits_media():
    """Другой кадр остаётся в том же фото-сообщении."""
    bot = RecordingBot()
    message = photo_message(bot, "telegram-id", "было", message_id=21)
    markup = _markup()

    shown = await ConfigScreen().show(message, "стало", "new-frame", markup, "old-frame")

    assert shown == Shown(21, "new-frame")
    assert _kinds(bot) == [EditMessageMedia]
    edited = bot.of(EditMessageMedia)[0]
    assert edited.message_id == 21
    assert edited.media.media == "new-frame"
    assert edited.media.caption == "стало"
    assert edited.media.parse_mode != "HTML"
    assert edited.reply_markup == markup


async def test_text_is_replaced_with_photo():
    """Текст в фото правкой не превратить: сначала новое фото, потом удаление."""
    bot = RecordingBot()
    message = text_message(bot, "вопрос", message_id=4)
    markup = _markup()

    shown = await ConfigScreen().show(message, "карточка", "AgAC", markup, None)

    assert shown == Shown(_SENT_ID, "AgAC")
    assert _kinds(bot) == [SendPhoto, DeleteMessage]
    sent = bot.of(SendPhoto)[0]
    assert sent.chat_id == 7
    assert sent.photo == "AgAC"
    assert sent.caption == "карточка"
    assert sent.reply_markup == markup
    deleted = bot.of(DeleteMessage)[0]
    assert deleted.chat_id == 7
    assert deleted.message_id == 4


async def test_photo_is_replaced_with_text():
    """Фото в текст правкой не превратить: сначала новый текст, потом удаление."""
    bot = RecordingBot()
    message = photo_message(bot, "AgAC", "карточка", message_id=4)
    markup = _markup()

    shown = await ConfigScreen().show(message, "вопрос", None, markup, "AgAC")

    assert shown == Shown(_SENT_ID, None)
    assert _kinds(bot) == [SendMessage, DeleteMessage]
    sent = bot.of(SendMessage)[0]
    assert sent.chat_id == 7
    assert sent.text == "вопрос"
    assert sent.reply_markup == markup
    deleted = bot.of(DeleteMessage)[0]
    assert deleted.message_id == 4


async def test_delete_error_does_not_block_replacement():
    """Сообщение уже не удалить — новая карточка всё равно считается показанной."""
    bot = RecordingBot()
    bot.fail(DeleteMessage, _bad("Bad Request: message to delete not found"))
    message = text_message(bot, "вопрос", message_id=4)

    shown = await ConfigScreen().show(message, "карточка", "AgAC", _markup(), None)

    assert shown == Shown(_SENT_ID, "AgAC")
    assert _kinds(bot) == [SendPhoto, DeleteMessage]


async def test_not_modified_text_keeps_current_photo():
    """Повтор того же текста не шлёт новое сообщение."""
    bot = RecordingBot()
    bot.fail(EditMessageText, _bad("Bad Request: message is not modified"))
    message = text_message(bot, "карточка", message_id=15)

    shown = await ConfigScreen().show(message, "карточка", None, _markup(), "кадр")

    assert shown == Shown(15, "кадр")
    assert _kinds(bot) == [EditMessageText]


async def test_not_modified_caption_keeps_current_photo():
    """Повтор той же подписи оставляет кадр, который уже стоит."""
    bot = RecordingBot()
    bot.fail(EditMessageCaption, _bad("Bad Request: message is not modified"))
    message = photo_message(bot, "telegram-id", "карточка", message_id=21)

    shown = await ConfigScreen().show(message, "карточка", "frame", _markup(), "frame")

    assert shown == Shown(21, "frame")
    assert _kinds(bot) == [EditMessageCaption]


async def test_not_modified_media_keeps_current_photo():
    """Неизменённый кадр не заменяется текстом и не получает новый file_id."""
    bot = RecordingBot()
    bot.fail(EditMessageMedia, _bad("Bad Request: message is not modified"))
    message = photo_message(bot, "telegram-id", "карточка", message_id=21)

    shown = await ConfigScreen().show(message, "карточка", "new-frame", _markup(), "old-frame")

    assert shown == Shown(21, "old-frame")
    assert _kinds(bot) == [EditMessageMedia]


async def test_missing_text_message_sends_new():
    """Сообщение для правки уже не найти — уходит новое текстовое, старое не трогаем."""
    bot = RecordingBot()
    bot.fail(EditMessageText, _bad("Bad Request: message to edit not found"))
    message = text_message(bot, "было", message_id=9)
    markup = _markup()

    shown = await ConfigScreen().show(message, "стало", None, markup, None)

    assert shown == Shown(_SENT_ID, None)
    assert _kinds(bot) == [EditMessageText, SendMessage]
    sent = bot.of(SendMessage)[0]
    assert sent.chat_id == 7
    assert sent.text == "стало"
    assert sent.reply_markup == markup


async def test_uneditable_caption_sends_new_photo():
    """Подпись уже нельзя править — то же фото уходит новым сообщением."""
    bot = RecordingBot()
    bot.fail(EditMessageCaption, _bad("Bad Request: message can't be edited"))
    message = photo_message(bot, "telegram-id", "было", message_id=9)
    markup = _markup()

    shown = await ConfigScreen().show(message, "стало", "frame", markup, "frame")

    assert shown == Shown(_SENT_ID, "frame")
    assert _kinds(bot) == [EditMessageCaption, SendPhoto]
    sent = bot.of(SendPhoto)[0]
    assert sent.chat_id == 7
    assert sent.photo == "frame"
    assert sent.caption == "стало"
    assert sent.reply_markup == markup


async def test_bad_new_file_id_on_edit_media_becomes_text():
    """Битый новый file_id в edit_media — текст новым сообщением, старое удаляется следом."""
    bot = RecordingBot()
    bot.fail(EditMessageMedia, _bad("Bad Request: wrong file identifier specified"))
    message = photo_message(bot, "telegram-id", "было", message_id=9)
    markup = _markup()

    shown = await ConfigScreen().show(message, "стало", "broken", markup, "old-frame")

    assert shown == Shown(_SENT_ID, None)
    assert _kinds(bot) == [EditMessageMedia, SendMessage, DeleteMessage]
    sent = bot.of(SendMessage)[0]
    assert sent.chat_id == 7
    assert sent.text == "стало"
    assert sent.reply_markup == markup
    deleted = bot.of(DeleteMessage)[0]
    assert deleted.message_id == 9
