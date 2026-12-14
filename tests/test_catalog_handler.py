"""Навигация витрины до выбора модели."""

import pytest
from aiogram.methods import EditMessageText, SendMessage

from catalog_kit import RecordingBot, callback, fsm, stock, text_message
from handlers.catalog import go_back, open_section, pick_step
from keyboards.callbacks import CatalogCB
from keyboards.menu import BTN_STICKS

pytestmark = pytest.mark.asyncio

# RecordingBot нумерует исходящие сообщения с 1000.
_SENT_ID = 1000


def _labels(markup) -> list[str]:
    return [button.text for row in markup.inline_keyboard for button in row]


def _button_value(markup, title: str) -> int:
    for row in markup.inline_keyboard:
        for button in row:
            if button.text == title:
                return CatalogCB.unpack(button.callback_data).value
    raise AssertionError(title)


async def _opened(session):
    """Две фирмы. У Bauer две модели, у каждой два хвата — вопросы сами не пропускаются."""
    for model_name in ("Flylite", "Fuse"):
        for grip in ("Левый", "Правый"):
            await stock(session, "Клюшки", "Bauer", model_name, {"Хват": grip}, 2, 7000)
    for grip in ("Левый", "Правый"):
        await stock(session, "Клюшки", "CCM", "JetSpeed", {"Хват": grip}, 2, 8000)
    bot = RecordingBot()
    state = fsm()
    await open_section(text_message(bot, BTN_STICKS), state, session)
    sent = bot.of(SendMessage)[-1]
    screen = text_message(bot, sent.text, message_id=_SENT_ID)
    return bot, state, screen, sent


async def test_open_sticks_asks_brand(shop_session):
    """Две фирмы в «Клюшках» — вопрос про фирму, без «Назад»."""
    _bot, _state, _screen, sent = await _opened(shop_session)

    assert sent.text == "Клюшки. Какая фирма?"
    assert _labels(sent.reply_markup) == ["Bauer", "CCM"]


async def test_pick_brand_asks_model(shop_session):
    """Bauer — вопрос про модель. Подписи кнопок моделей не проверяем."""
    bot, state, screen, sent = await _opened(shop_session)
    brand_id = _button_value(sent.reply_markup, "Bauer")
    picked = CatalogCB(step="brand", value=brand_id)

    await pick_step(callback(bot, screen, picked.pack()), picked, state, shop_session)

    edited = bot.of(EditMessageText)[-1]
    assert edited.text.startswith("Клюшки · Bauer. Какая модель?")
    assert "« Назад" in _labels(edited.reply_markup)


async def test_back_from_model_returns_to_brand(shop_session):
    """«Назад» с моделей снова спрашивает фирму."""
    bot, state, screen, sent = await _opened(shop_session)
    brand_id = _button_value(sent.reply_markup, "Bauer")
    picked = CatalogCB(step="brand", value=brand_id)
    await pick_step(callback(bot, screen, picked.pack()), picked, state, shop_session)

    await go_back(callback(bot, screen, CatalogCB(step="back").pack()), state, shop_session)

    edited = bot.of(EditMessageText)[-1]
    assert edited.text == "Клюшки. Какая фирма?"
    assert _labels(edited.reply_markup) == ["Bauer", "CCM"]


async def test_empty_state_says_restart(shop_session):
    """Пустой FSM: колбэк каталога просит начать сначала."""
    bot = RecordingBot()
    query = CatalogCB(step="brand", value=1)

    await pick_step(
        callback(bot, text_message(bot, BTN_STICKS), query.pack()),
        query,
        fsm(),
        shop_session,
    )

    assert bot.alerts() == ["Начни сначала"]


async def test_unknown_value_says_gone(shop_session):
    """Фирмы с таким id в остатке нет."""
    bot, state, screen, _sent = await _opened(shop_session)
    missing = CatalogCB(step="brand", value=0)

    await pick_step(callback(bot, screen, missing.pack()), missing, state, shop_session)

    assert bot.alerts() == ["Этого уже нет"]
