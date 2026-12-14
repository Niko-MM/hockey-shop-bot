"""Навигация витрины до выбора модели и карточка-конфигуратор."""

import pytest
from aiogram.methods import (
    AnswerCallbackQuery,
    DeleteMessage,
    EditMessageMedia,
    EditMessageReplyMarkup,
    EditMessageText,
    SendMessage,
    SendPhoto,
)

from catalog_kit import RecordingBot, callback, fsm, photo_message, stock, text_message
from db.shop_models import ShopBatch
from handlers.catalog import (
    _has_progress,
    _open_config,
    config_attr,
    config_back,
    config_qty,
    go_back,
    open_section,
    pick_step,
)
from keyboards.callbacks import CatalogCB, CfgCB
from keyboards.menu import BTN_STICKS
from services.catalog.selection import Selection
from services.catalog.stock import StockLoader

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


def _cfg_button(markup, title: str) -> CfgCB:
    for row in markup.inline_keyboard:
        for button in row:
            if button.text.removeprefix("✅ ") == title:
                return CfgCB.unpack(button.callback_data)
    raise AssertionError(f"{title}: {_labels(markup)}")


async def _configured(session, model_id: int):
    """FSM с выбранной моделью, затем первая карточка."""
    items = await StockLoader().load(session, "sticks")
    head = next(item for item in items if item.model_id == model_id)
    selection = Selection(
        section="sticks",
        category_id=head.category_id,
        brand_id=head.brand_id,
        model_id=head.model_id,
    )
    bot = RecordingBot()
    state = fsm()
    await state.set_data(selection.to_state())
    await _open_config(text_message(bot, BTN_STICKS), state, selection, items, fresh=True)
    return bot, state


def _screen(bot: RecordingBot, cfg: dict):
    """Сообщение карточки с тем id, который лежит в cfg."""
    if cfg["photo"]:
        return photo_message(bot, cfg["photo"], "карточка", message_id=cfg["msg_id"])
    sent = bot.of(SendMessage)[-1]
    return text_message(bot, sent.text or "", message_id=cfg["msg_id"])


async def _tap(bot, state, session, query: CfgCB, handler) -> None:
    data = await state.get_data()
    screen = _screen(bot, data["cfg"])
    await handler(callback(bot, screen, query.pack()), query, state, session)


async def _step_qty(bot, state, session, action: str) -> None:
    cfg = (await state.get_data())["cfg"]
    await _tap(bot, state, session, CfgCB(action=action, v=cfg["v"]), config_qty)


async def test_open_config_sends_photo_and_stores_version(shop_session):
    """Фото модели уходит с ценой одной штуки. cfg помнит id сообщения и версию 1."""
    created = await stock(
        shop_session,
        "Клюшки",
        "Bauer",
        "Flylite",
        {"Хват": "Левый", "Флекс": "77", "Цвет": "Синий"},
        2,
        7000,
        photos=("AgAC_general",),
    )

    bot, state = await _configured(shop_session, created["model_id"])

    sent = bot.of(SendPhoto)
    assert len(sent) == 1
    assert "Цена: 7 000 ₽" in (sent[0].caption or "")
    cfg = (await state.get_data())["cfg"]
    assert cfg["msg_id"] == _SENT_ID
    assert cfg["v"] == 1
    assert cfg["busy"] is False
    assert cfg["photo"] == "AgAC_general"


async def test_switch_to_color_photo_edits_same_message(shop_session):
    """Цвет со своим кадром меняет фото в том же сообщении. Версия становится 2."""
    white = await stock(
        shop_session,
        "Клюшки",
        "Bauer",
        "Flylite",
        {"Хват": "Левый", "Флекс": "70", "Цвет": "Белый"},
        2,
        7000,
        photos=("AgAC_general",),
    )
    await stock(
        shop_session,
        "Клюшки",
        "Bauer",
        "Flylite",
        {"Хват": "Левый", "Флекс": "70", "Цвет": "Синий"},
        2,
        7000,
        color_photos=("AgAC_blue",),
    )
    bot, state = await _configured(shop_session, white["model_id"])
    opened = (await state.get_data())["cfg"]
    sent = bot.of(SendPhoto)[0]
    assert sent.photo == "AgAC_general"

    query = _cfg_button(sent.reply_markup, "Синий")
    await _tap(bot, state, shop_session, query, config_attr)

    edited = bot.of(EditMessageMedia)
    assert len(edited) == 1
    assert edited[0].message_id == opened["msg_id"]
    assert edited[0].media.media == "AgAC_blue"
    cfg = (await state.get_data())["cfg"]
    assert cfg["v"] == 2
    assert cfg["msg_id"] == opened["msg_id"]
    assert cfg["photo"] == "AgAC_blue"


async def test_missing_combo_picks_nearest_and_toasts(shop_session):
    """Триколора при флексе 70 нет. Флекс подстраивается, подсказка говорит «подобрали»."""
    left = await stock(
        shop_session,
        "Клюшки",
        "Bauer",
        "Flylite",
        {"Хват": "Левый", "Флекс": "70", "Цвет": "Синий"},
        3,
        7000,
    )
    tri = await stock(
        shop_session,
        "Клюшки",
        "Bauer",
        "Flylite",
        {"Хват": "Левый", "Флекс": "77", "Цвет": "Триколор"},
        2,
        7000,
    )
    bot, state = await _configured(shop_session, left["model_id"])
    sent = bot.of(SendMessage)[-1]

    await _tap(bot, state, shop_session, _cfg_button(sent.reply_markup, "Триколор"), config_attr)

    answer = bot.of(AnswerCallbackQuery)[-1]
    assert answer.text == "Такого сочетания нет — подобрали: Флекс 77"
    assert not answer.show_alert
    flex_attr, flex_70 = left["values"]["Флекс"]
    _attr, flex_77 = tri["values"]["Флекс"]
    color_attr, tricolor = tri["values"]["Цвет"]
    picked = {attr_id: value_id for attr_id, value_id in (await state.get_data())["cfg"]["picked"]}
    assert picked[flex_attr] == flex_77
    assert picked[flex_attr] != flex_70
    assert picked[color_attr] == tricolor


async def test_plus_stops_at_section_limit_or_stock(shop_session):
    """«+» доходит до потолка клюшек или до остатка. Лишний тап не перерисовывает карточку.

    На одной штуке «−» говорит про минимум и тоже не трогает сообщение.
    """
    capped = await stock(
        shop_session,
        "Клюшки",
        "Bauer",
        "Flylite",
        {"Хват": "Левый"},
        5,
        7000,
    )
    bot, state = await _configured(shop_session, capped["model_id"])
    assert bot.of(EditMessageText) == []

    await _step_qty(bot, state, shop_session, "dec")

    assert bot.of(EditMessageText) == []
    assert bot.of(AnswerCallbackQuery)[-1].text == "Минимум 1 шт"
    assert (await state.get_data())["cfg"]["qty"] == 1
    for qty in (2, 3):
        await _step_qty(bot, state, shop_session, "inc")
        assert (await state.get_data())["cfg"]["qty"] == qty
    edits = len(bot.of(EditMessageText))
    await _step_qty(bot, state, shop_session, "inc")
    assert len(bot.of(EditMessageText)) == edits
    assert (await state.get_data())["cfg"]["qty"] == 3
    assert bot.of(AnswerCallbackQuery)[-1].text == "В одной заявке — до 3 шт"

    short = await stock(
        shop_session,
        "Клюшки",
        "Bauer",
        "Fuse",
        {"Хват": "Левый"},
        2,
        7000,
    )
    bot, state = await _configured(shop_session, short["model_id"])
    await _step_qty(bot, state, shop_session, "inc")
    assert (await state.get_data())["cfg"]["qty"] == 2
    edits = len(bot.of(EditMessageText))
    await _step_qty(bot, state, shop_session, "inc")
    assert len(bot.of(EditMessageText)) == edits
    assert (await state.get_data())["cfg"]["qty"] == 2
    assert bot.of(AnswerCallbackQuery)[-1].text == "В наличии только 2 шт"


async def test_stale_message_alerts_and_old_version_is_quiet(shop_session):
    """Чужое сообщение — alert и снятые кнопки. Старая версия того же сообщения молчит."""
    created = await stock(
        shop_session,
        "Клюшки",
        "Bauer",
        "Flylite",
        {"Хват": "Левый"},
        2,
        7000,
    )
    bot, state = await _configured(shop_session, created["model_id"])
    cfg = (await state.get_data())["cfg"]
    foreign = text_message(bot, "чужая карточка", message_id=5)
    stale = CfgCB(action="inc", v=cfg["v"])

    await config_qty(callback(bot, foreign, stale.pack()), stale, state, shop_session)

    assert bot.alerts() == [
        "Эта карточка устарела. Откройте товар заново через меню ниже."
    ]
    cleared = bot.of(EditMessageReplyMarkup)
    assert len(cleared) == 1
    assert cleared[0].message_id == foreign.message_id
    assert cleared[0].reply_markup is None
    assert (await state.get_data())["cfg"]["v"] == cfg["v"]

    before = len(bot.calls)
    old = CfgCB(action="inc", v=cfg["v"] - 1)
    screen = text_message(bot, "карточка", message_id=cfg["msg_id"])
    await config_qty(callback(bot, screen, old.pack()), old, state, shop_session)

    assert [type(call) for call in bot.calls[before:]] == [AnswerCallbackQuery]
    assert bot.calls[-1].text is None
    assert not bot.calls[-1].show_alert
    assert bot.alerts() == [
        "Эта карточка устарела. Откройте товар заново через меню ниже."
    ]
    assert (await state.get_data())["cfg"]["v"] == cfg["v"]


async def test_model_without_photo_stays_text(shop_session):
    """Без снимка карточка — текст. Смена хвата правит текст и не шлёт фото."""
    left = await stock(
        shop_session,
        "Клюшки",
        "Bauer",
        "Flylite",
        {"Хват": "Левый"},
        2,
        7000,
    )
    await stock(
        shop_session,
        "Клюшки",
        "Bauer",
        "Flylite",
        {"Хват": "Правый"},
        2,
        7000,
    )
    bot, state = await _configured(shop_session, left["model_id"])
    sent = bot.of(SendMessage)[-1]
    assert "Цена: 7 000 ₽" in (sent.text or "")
    assert bot.of(SendPhoto) == []

    await _tap(bot, state, shop_session, _cfg_button(sent.reply_markup, "Правый"), config_attr)

    assert bot.of(SendPhoto) == []
    edited = bot.of(EditMessageText)
    assert len(edited) == 1
    assert edited[0].message_id == _SENT_ID
    assert "Хват: Правый" in (edited[0].text or "")
    assert (await state.get_data())["cfg"]["v"] == 2
    assert (await state.get_data())["cfg"]["photo"] is None


async def test_back_from_photo_card_asks_model(shop_session):
    """«Назад» с фото-карточки удаляет её и спрашивает модель. cfg в FSM не остаётся."""
    photo = await stock(
        shop_session,
        "Клюшки",
        "Bauer",
        "Flylite",
        {"Хват": "Левый"},
        2,
        7000,
        photos=("AgAC_general",),
    )
    await stock(
        shop_session,
        "Клюшки",
        "Bauer",
        "Fuse",
        {"Хват": "Левый"},
        2,
        7000,
    )
    bot, state = await _configured(shop_session, photo["model_id"])
    sent = bot.of(SendPhoto)[0]
    cfg = (await state.get_data())["cfg"]

    await _tap(bot, state, shop_session, _cfg_button(sent.reply_markup, "« Назад"), config_back)

    deleted = bot.of(DeleteMessage)
    assert [call.message_id for call in deleted] == [cfg["msg_id"]]
    question = bot.of(SendMessage)[-1]
    assert "Какая модель?" in (question.text or "")
    assert "cfg" not in await state.get_data()


async def test_auto_brand_and_model_hide_back(shop_session):
    """Фирма и модель в auto, _has_progress ложен — на карточке нет «Назад».

    Категория тоже в auto: иначе это ручной шаг и кнопка нужна.
    """
    created = await stock(
        shop_session,
        "Клюшки",
        "Bauer",
        "Flylite",
        {"Хват": "Левый"},
        2,
        7000,
    )
    items = await StockLoader().load(shop_session, "sticks")
    head = next(item for item in items if item.model_id == created["model_id"])
    selection = Selection(
        section="sticks",
        category_id=head.category_id,
        brand_id=head.brand_id,
        model_id=head.model_id,
        auto={"category", "brand", "model"},
    )
    assert _has_progress(selection) is False
    bot = RecordingBot()
    state = fsm()

    await _open_config(text_message(bot, BTN_STICKS), state, selection, items, fresh=True)

    sent = bot.of(SendMessage)[-1]
    assert "« Назад" not in _labels(sent.reply_markup)


async def test_gone_model_alerts_and_asks_model(shop_session):
    """Модель раскупили: alert и вопрос, какая модель ещё есть."""
    gone = await stock(
        shop_session,
        "Клюшки",
        "Bauer",
        "Flylite",
        {"Хват": "Левый"},
        2,
        7000,
    )
    await stock(shop_session, "Клюшки", "Bauer", "Fuse", {"Хват": "Левый"}, 2, 7000)
    await stock(shop_session, "Клюшки", "Bauer", "Vapor", {"Хват": "Левый"}, 2, 7000)
    bot, state = await _configured(shop_session, gone["model_id"])
    batch = await shop_session.get(ShopBatch, gone["batch_id"])
    assert batch is not None
    batch.remaining_quantity = 0
    await shop_session.flush()
    cfg = (await state.get_data())["cfg"]

    await _tap(bot, state, shop_session, CfgCB(action="attr", v=cfg["v"]), config_attr)

    assert bot.alerts() == ["Эта модель закончилась"]
    question = bot.of(EditMessageText)[-1]
    assert "Какая модель?" in (question.text or "")
    assert "cfg" not in await state.get_data()
