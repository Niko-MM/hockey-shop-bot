"""Навигация витрины до выбора модели и карточка-конфигуратор."""

from decimal import Decimal

import pytest
from aiogram import F
from aiogram.exceptions import TelegramNetworkError
from aiogram.methods import (
    AnswerCallbackQuery,
    DeleteMessage,
    DeleteMessages,
    EditMessageCaption,
    EditMessageMedia,
    EditMessageReplyMarkup,
    EditMessageText,
    SendMessage,
    SendPhoto,
)
from sqlalchemy import select

from catalog_kit import RecordingBot, callback, fsm, photo_message, stock, text_message
from config import settings
from db.shop_models import Customer, ReservationStatus, ShopBatch, ShopReservation
import handlers.catalog as catalog_handlers
from handlers.catalog import (
    _has_progress,
    _open_config,
    config_attr,
    config_back,
    config_buy,
    config_qty,
    go_back,
    open_section,
    pick_step,
    router,
)
from keyboards.callbacks import CatalogCB, CfgCB
from keyboards.menu import BTN_STICKS
from repositories.admins import AdminRepository
from services.catalog.selection import Selection
from services.catalog.stock import StockLoader
from services.order_code import order_code

pytestmark = pytest.mark.asyncio

# RecordingBot нумерует исходящие сообщения с 1000.
_SENT_ID = 1000
# Покупатель в catalog_kit — чат 7. Персонал — другие id, чтобы отделить рассылку.
OWNER = 91001
ADMIN = 91002


def _labels(markup) -> list[str]:
    return [button.text for row in markup.inline_keyboard for button in row]


def _button_value(markup, title: str) -> int:
    for row in markup.inline_keyboard:
        for button in row:
            if button.text == title:
                return CatalogCB.unpack(button.callback_data).value
    raise AssertionError(title)


def _button_by_prefix(markup, prefix: str) -> CatalogCB:
    for row in markup.inline_keyboard:
        for button in row:
            if button.text.startswith(prefix):
                return CatalogCB.unpack(button.callback_data)
    raise AssertionError(prefix)


def _has_reserve(markup) -> bool:
    return any(label.startswith("✅ Забронировать ·") for label in _labels(markup))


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


async def test_reopen_section_does_not_delete_messages(shop_session):
    """Повторное открытие раздела не вызывает DeleteMessages.

    Старый ключ album в FSM тоже не заставляет снимать сообщения пачкой.
    """
    bot, state, _screen, first = await _opened(shop_session)
    await state.update_data(album=[11, 12])

    await open_section(text_message(bot, BTN_STICKS, message_id=2), state, shop_session)

    assert bot.of(DeleteMessages) == []
    again = bot.of(SendMessage)[-1]
    assert again.text == first.text
    assert "album" not in await state.get_data()


async def test_old_nav_message_does_not_change_selection(shop_session):
    """Два открытия раздела: фирма в первом сообщении — alert, выбор второго тот же."""
    bot, state, _screen, first = await _opened(shop_session)
    await open_section(text_message(bot, BTN_STICKS, message_id=2), state, shop_session)
    current = await state.get_data()
    brand = CatalogCB(step="brand", value=_button_value(first.reply_markup, "Bauer"))
    old = text_message(bot, first.text or "", message_id=_SENT_ID)

    await pick_step(callback(bot, old, brand.pack()), brand, state, shop_session)

    assert bot.alerts() == ["Это старое сообщение — выберите заново в последнем"]
    cleared = bot.of(EditMessageReplyMarkup)
    assert len(cleared) == 1
    assert cleared[0].message_id == _SENT_ID
    assert cleared[0].reply_markup is None
    assert current["nav_msg"] == _SENT_ID + 1
    assert current["brand_id"] is None
    assert await state.get_data() == current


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


async def test_pick_model_edits_text_into_reserve_card(shop_session):
    """Модель без фото: вопрос правится на карточку с «Забронировать», хват уже не спрашиваем."""
    bot, state, screen, sent = await _opened(shop_session)
    brand = CatalogCB(step="brand", value=_button_value(sent.reply_markup, "Bauer"))
    await pick_step(callback(bot, screen, brand.pack()), brand, state, shop_session)
    models = bot.of(EditMessageText)[-1]
    model = _button_by_prefix(models.reply_markup, "Flylite")

    await pick_step(callback(bot, screen, model.pack()), model, state, shop_session)

    card = bot.of(EditMessageText)[-1]
    assert "Цена:" in (card.text or "")
    assert "Какая модель?" not in (card.text or "")
    assert _has_reserve(card.reply_markup)
    assert bot.of(SendPhoto) == []
    data = await state.get_data()
    assert data["picked"] == []
    assert data["qty"] == 0
    assert "cfg" in data


async def test_pick_model_sends_photo_card(shop_session):
    """У модели есть кадр: вместо вопроса уходит фото с кнопкой брони."""
    for grip in ("Левый", "Правый"):
        await stock(
            shop_session,
            "Клюшки",
            "Bauer",
            "Flylite",
            {"Хват": grip},
            2,
            7000,
            photos=("AgAC_fly",),
        )
    await stock(shop_session, "Клюшки", "Bauer", "Fuse", {"Хват": "Левый"}, 2, 8000)
    bot = RecordingBot()
    state = fsm()
    await open_section(text_message(bot, BTN_STICKS), state, shop_session)
    question = bot.of(SendMessage)[-1]
    model = _button_by_prefix(question.reply_markup, "Flylite")
    screen = text_message(bot, question.text or "", message_id=_SENT_ID)

    await pick_step(callback(bot, screen, model.pack()), model, state, shop_session)

    sent = bot.of(SendPhoto)
    assert len(sent) == 1
    assert sent[0].photo == "AgAC_fly"
    assert _has_reserve(sent[0].reply_markup)
    assert "Какая модель?" not in (sent[0].caption or "")


async def test_auto_section_opens_card_fresh(shop_session):
    """Категория, фирма и модель одни: карточка сразу новым сообщением из меню."""
    await stock(
        shop_session,
        "Клюшки",
        "Bauer",
        "Flylite",
        {"Хват": "Левый"},
        2,
        7000,
        photos=("AgAC_only",),
    )
    bot = RecordingBot()
    state = fsm()

    await open_section(text_message(bot, BTN_STICKS), state, shop_session)

    assert bot.of(SendMessage) == []
    assert bot.of(EditMessageText) == []
    sent = bot.of(SendPhoto)
    assert len(sent) == 1
    assert sent[0].photo == "AgAC_only"
    assert _has_reserve(sent[0].reply_markup)
    data = await state.get_data()
    assert data["model_id"] is not None
    assert data["picked"] == []
    assert data["qty"] == 0
    assert "qty" not in data["auto"]
    assert not any(key.startswith("attr:") for key in data["auto"])
    assert data["cfg"]["msg_id"] == _SENT_ID
    assert data["cfg"]["v"] == 1


async def test_checkout_callback_is_not_handled():
    """Старый CatalogCB(step='checkout') не попадает в pick_step, хендлера checkout нет."""
    assert not hasattr(catalog_handlers, "checkout")
    assert not hasattr(catalog_handlers, "confirm_order")
    handler = next(
        item for item in router.callback_query.handlers if item.callback is pick_step
    )
    bot = RecordingBot()
    screen = text_message(bot, "экран")

    async def accepted(step: str) -> bool:
        query = callback(bot, screen, CatalogCB(step=step).pack())
        ok, _payload = await handler.check(query)
        return ok

    assert await accepted("checkout") is False
    assert await accepted("confirm") is False
    assert await accepted("category") is True
    assert await accepted("brand") is True
    assert await accepted("model") is True
    nav = CatalogCB.filter(F.step.in_({"category", "brand", "model"}))
    checkout = callback(bot, screen, CatalogCB(step="checkout").pack())
    assert await nav(checkout) is False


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
    """«Назад» с фото-карточки заменяет сообщение текстом вопроса. cfg в FSM не остаётся."""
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


def _plain(call) -> str:
    text = getattr(call, "text", None)
    if isinstance(text, str):
        return text
    caption = getattr(call, "caption", None)
    return caption if isinstance(caption, str) else ""


def _accepted_edit(call) -> bool:
    return isinstance(call, (EditMessageText, EditMessageCaption)) and "заполните данные и отправьте менеджеру" in _plain(call)


def _staff_send(call) -> bool:
    return isinstance(call, (SendMessage, SendPhoto)) and call.chat_id in {OWNER, ADMIN}


def _first(calls, predicate) -> int:
    for index, call in enumerate(calls):
        if predicate(call):
            return index
    raise AssertionError("вызов не найден")


async def _owners(session, monkeypatch) -> None:
    monkeypatch.setattr(settings, "owner_ids", [OWNER])
    await AdminRepository(session).add(ADMIN, "Админ", "admin", OWNER)


async def _stored(session) -> list[ShopReservation]:
    rows = await session.scalars(select(ShopReservation).order_by(ShopReservation.id))
    return list(rows.all())


async def _buy(bot, state, session) -> None:
    cfg = (await state.get_data())["cfg"]
    await _tap(bot, state, session, CfgCB(action="buy", v=cfg["v"]), config_buy)


async def _hold(session, batch_id: int, qty: int) -> None:
    """Чужая waiting-бронь. Свободный остаток партии уменьшается на qty."""
    customer = Customer(telegram_id=99, name="Другой", username=None)
    session.add(customer)
    await session.flush()
    session.add(
        ShopReservation(
            batch_id=batch_id,
            customer_id=customer.id,
            quantity=qty,
            unit_price=Decimal(7000),
            status=ReservationStatus.WAITING,
        )
    )
    await session.flush()


async def test_buy_reserves_batch_before_staff(shop_session, monkeypatch):
    """Две штуки уходят в waiting. Ответ покупателю раньше любой отправки персоналу."""
    await _owners(shop_session, monkeypatch)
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
    await state.update_data(cfg={**cfg, "qty": 2})

    await _buy(bot, state, shop_session)

    stored = await _stored(shop_session)
    assert len(stored) == 1
    row = stored[0]
    assert row.status == ReservationStatus.WAITING
    assert row.batch_id == created["batch_id"]
    assert row.quantity == 2
    assert row.order_no is not None
    buyer = await shop_session.get(Customer, row.customer_id)
    assert buyer is not None
    assert buyer.telegram_id == 7
    answer_at = _first(bot.calls, lambda call: isinstance(call, AnswerCallbackQuery))
    edit_at = _first(bot.calls, _accepted_edit)
    template_at = _first(
        bot.calls,
        lambda call: isinstance(call, SendMessage) and "<pre>" in _plain(call),
    )
    staff_at = _first(bot.calls, _staff_send)
    assert answer_at < staff_at
    assert edit_at < staff_at
    assert template_at < staff_at
    assert order_code(row.order_no) in _plain(bot.calls[edit_at])
    assert [call.chat_id for call in bot.calls if _staff_send(call)] == [OWNER, ADMIN]
    assert await state.get_data() == {}


async def test_buy_reaches_admin_when_owner_is_offline(shop_session, monkeypatch):
    """Сеть владельца недоступна. Покупатель уже получил «принята» и шаблон, админ — карточку."""
    await _owners(shop_session, monkeypatch)
    created = await stock(
        shop_session,
        "Клюшки",
        "Bauer",
        "Flylite",
        {"Хват": "Левый"},
        1,
        7000,
    )
    bot, state = await _configured(shop_session, created["model_id"])
    bot.fail(
        SendMessage,
        TelegramNetworkError(
            method=SendMessage(chat_id=OWNER, text="заявка"),
            message="timeout",
        ),
        when=lambda method: method.chat_id == OWNER,
    )

    await _buy(bot, state, shop_session)

    assert any("Заказ ещё не оформлен" in (call.text or "") for call in bot.of(EditMessageText))
    templates = [
        call
        for call in bot.of(SendMessage)
        if call.chat_id not in {OWNER, ADMIN} and "<pre>" in _plain(call)
    ]
    assert len(templates) == 1
    admin_cards = [
        call
        for call in bot.of(SendMessage)
        if call.chat_id == ADMIN and "Новая бронь" in _plain(call)
    ]
    assert len(admin_cards) == 1
    stored = await _stored(shop_session)
    assert len(stored) == 1
    assert stored[0].admin_chat_id == ADMIN
    assert await state.get_data() == {}


async def test_second_tap_while_busy_does_not_reserve(shop_session, monkeypatch):
    """Повторный тап по уже идущей заявке только предупреждает."""
    await _owners(shop_session, monkeypatch)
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
    await state.update_data(cfg={**cfg, "busy": True})

    await _buy(bot, state, shop_session)

    assert bot.alerts() == ["Заявка уже оформляется"]
    assert await _stored(shop_session) == []


async def test_buy_stops_when_another_reservation_took_stock(shop_session, monkeypatch):
    """До нажатия чужая бронь уменьшила остаток. Новой брони нет, карточка перерисована."""
    await _owners(shop_session, monkeypatch)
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
    await state.update_data(cfg={**cfg, "qty": 2})
    await _hold(shop_session, created["batch_id"], 1)
    edits = len(bot.of(EditMessageText))

    await _buy(bot, state, shop_session)

    alerts = bot.alerts()
    assert len(alerts) == 1
    assert "Наличие изменилось" in alerts[0] or "забронировать нельзя" in alerts[0]
    assert len(bot.of(EditMessageText)) > edits
    stored = await _stored(shop_session)
    assert len(stored) == 1
    holder = await shop_session.get(Customer, stored[0].customer_id)
    assert holder is not None
    assert holder.telegram_id != 7


async def test_buy_when_variant_disappears_does_not_reserve(shop_session, monkeypatch):
    """Выбранного хвата уже нет, второй ещё есть. Брони нет, просим проверить карточку."""
    await _owners(shop_session, monkeypatch)
    left = await stock(
        shop_session,
        "Клюшки",
        "Bauer",
        "Flylite",
        {"Хват": "Левый"},
        2,
        7000,
    )
    right = await stock(
        shop_session,
        "Клюшки",
        "Bauer",
        "Flylite",
        {"Хват": "Правый"},
        2,
        7000,
    )
    bot, state = await _configured(shop_session, left["model_id"])
    cfg = (await state.get_data())["cfg"]
    grip_attr, left_value = left["values"]["Хват"]
    _grip_attr, right_value = right["values"]["Хват"]
    picked = {int(attr_id): int(value_id) for attr_id, value_id in cfg["picked"]}
    if picked[grip_attr] == left_value:
        gone_id = left["batch_id"]
        stayed = "Правый"
    else:
        assert picked[grip_attr] == right_value
        gone_id = right["batch_id"]
        stayed = "Левый"
    batch = await shop_session.get(ShopBatch, gone_id)
    assert batch is not None
    batch.remaining_quantity = 0
    await shop_session.flush()

    await _buy(bot, state, shop_session)

    assert bot.alerts() == ["Наличие изменилось — проверьте карточку"]
    assert stayed in (bot.of(EditMessageText)[-1].text or "")
    assert await _stored(shop_session) == []
