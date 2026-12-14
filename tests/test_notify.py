import logging

import pytest
from aiogram.exceptions import (
    TelegramBadRequest,
    TelegramForbiddenError,
    TelegramNetworkError,
    TelegramRetryAfter,
)
from aiogram.methods import SendMessage
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from config import settings
from repositories.admins import AdminRepository
from services.notify import StaffNotifier

pytestmark = pytest.mark.asyncio

OWNER_ID = 91001
ADMIN_ID = 91002


class _Message:
    def __init__(self, message_id: int) -> None:
        self.message_id = message_id


class _Bot:
    """Бот без сети: запоминает вызовы и может отказать одному чату.

    errors — исключение send_message для конкретного chat_id.
    """

    def __init__(
        self,
        blocked: set[int] | None = None,
        *,
        bad_photo: bool = False,
        errors: dict[int, Exception] | None = None,
    ) -> None:
        self.blocked = blocked or set()
        self.bad_photo = bad_photo
        self.errors = errors or {}
        self.calls: list[tuple[object, ...]] = []
        self._next_id = 100

    def _next_message(self) -> _Message:
        self._next_id += 1
        return _Message(self._next_id)

    def _reject_if_blocked(self, chat_id: int, text: str) -> None:
        if chat_id not in self.blocked:
            return
        raise TelegramForbiddenError(
            method=SendMessage(chat_id=chat_id, text=text),
            message="Forbidden: bot can't initiate conversation with a user",
        )

    def _reject_bad_photo(self, chat_id: int) -> None:
        if not self.bad_photo:
            return
        raise TelegramBadRequest(
            method=SendMessage(chat_id=chat_id, text="фото"),
            message="Bad Request: wrong file identifier specified",
        )

    async def send_message(self, chat_id: int, text: str, reply_markup=None) -> _Message:
        self.calls.append(("message", chat_id, text, reply_markup))
        error = self.errors.get(chat_id)
        if error is not None:
            raise error
        self._reject_if_blocked(chat_id, text)
        return self._next_message()

    async def send_photo(self, chat_id: int, photo: str, caption: str | None = None, reply_markup=None) -> _Message:
        self.calls.append(("photo", chat_id, photo, caption, reply_markup))
        self._reject_bad_photo(chat_id)
        self._reject_if_blocked(chat_id, caption or "фото")
        return self._next_message()

    async def send_media_group(self, chat_id: int, media) -> list[_Message]:
        self.calls.append(("album", chat_id, media))
        self._reject_bad_photo(chat_id)
        self._reject_if_blocked(chat_id, "альбом")
        return [self._next_message() for _ in media]


def _buttons() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="Продажа", callback_data="sale")]]
    )


async def test_send_skips_forbidden_recipient(shop_session, monkeypatch):
    monkeypatch.setattr(settings, "owner_ids", [OWNER_ID, OWNER_ID])
    # Владелец уже в OWNER_IDS: вторая строка в admins не должна дать вторую отправку.
    await AdminRepository(shop_session).add(OWNER_ID, "Владелец", None, None)
    await AdminRepository(shop_session).add(ADMIN_ID, "Админ", "admin", OWNER_ID)
    bot = _Bot(blocked={OWNER_ID})
    notifier = StaffNotifier(bot, shop_session)

    assert await notifier.recipients() == [OWNER_ID, ADMIN_ID]
    delivered = await notifier.send("Новая заявка")

    assert [call[1] for call in bot.calls] == [OWNER_ID, ADMIN_ID]
    assert delivered == [(ADMIN_ID, 101, "text")]


async def test_send_photo_keeps_caption_and_buttons(shop_session, monkeypatch):
    monkeypatch.setattr(settings, "owner_ids", [OWNER_ID])
    bot = _Bot()
    markup = _buttons()
    caption = "я" * 1100

    delivered = await StaffNotifier(bot, shop_session).send(caption, markup, ["file-1"])

    assert delivered == [(OWNER_ID, 101, "photo")]
    assert bot.calls == [("photo", OWNER_ID, "file-1", caption[:1024], markup)]


async def test_send_album_puts_buttons_on_the_next_message(shop_session, monkeypatch):
    monkeypatch.setattr(settings, "owner_ids", [OWNER_ID])
    bot = _Bot()
    markup = _buttons()

    delivered = await StaffNotifier(bot, shop_session).send("Карточка", markup, ["a", "b"])

    assert delivered == [(OWNER_ID, 103, "text")]
    kind, chat_id, media = bot.calls[0]
    assert (kind, chat_id) == ("album", OWNER_ID)
    assert [item.media for item in media] == ["a", "b"]
    assert media[0].caption == "Карточка"
    assert media[1].caption is None
    assert bot.calls[1] == ("message", OWNER_ID, "Продажа или отмена.", markup)


async def test_send_bad_photo_falls_back_to_text(shop_session, monkeypatch):
    monkeypatch.setattr(settings, "owner_ids", [OWNER_ID])
    bot = _Bot(bad_photo=True)
    markup = _buttons()

    delivered = await StaffNotifier(bot, shop_session).send("Карточка", markup, ["broken-file"])

    assert delivered == [(OWNER_ID, 101, "text")]
    assert bot.calls[0][0] == "photo"
    assert bot.calls[1] == ("message", OWNER_ID, "Карточка", markup)


async def test_send_bad_album_falls_back_to_text(shop_session, monkeypatch):
    monkeypatch.setattr(settings, "owner_ids", [OWNER_ID])
    bot = _Bot(bad_photo=True)
    markup = _buttons()

    delivered = await StaffNotifier(bot, shop_session).send("Карточка", markup, ["a", "b"])

    assert delivered == [(OWNER_ID, 101, "text")]
    assert bot.calls[0][0] == "album"
    assert bot.calls[1] == ("message", OWNER_ID, "Карточка", markup)


async def _owner_error_still_reaches_admin(shop_session, monkeypatch, caplog, error: Exception):
    monkeypatch.setattr(settings, "owner_ids", [OWNER_ID])
    await AdminRepository(shop_session).add(ADMIN_ID, "Админ", "admin", OWNER_ID)
    bot = _Bot(errors={OWNER_ID: error})

    with caplog.at_level(logging.WARNING, logger="services.notify"):
        delivered = await StaffNotifier(bot, shop_session).send("Новая заявка")

    assert [call[1] for call in bot.calls] == [OWNER_ID, ADMIN_ID]
    assert delivered == [(ADMIN_ID, 101, "text")]
    assert any(
        record.message == f"Карточка для {OWNER_ID} не доставлена: {error}"
        for record in caplog.records
    )


async def test_bad_request_on_owner_still_reaches_admin(shop_session, monkeypatch, caplog):
    await _owner_error_still_reaches_admin(
        shop_session,
        monkeypatch,
        caplog,
        TelegramBadRequest(
            method=SendMessage(chat_id=OWNER_ID, text="Новая заявка"),
            message="chat not found",
        ),
    )


async def test_network_error_on_owner_still_reaches_admin(shop_session, monkeypatch, caplog):
    await _owner_error_still_reaches_admin(
        shop_session,
        monkeypatch,
        caplog,
        TelegramNetworkError(
            method=SendMessage(chat_id=OWNER_ID, text="Новая заявка"),
            message="timeout",
        ),
    )


async def test_retry_after_on_owner_still_reaches_admin(shop_session, monkeypatch, caplog):
    await _owner_error_still_reaches_admin(
        shop_session,
        monkeypatch,
        caplog,
        TelegramRetryAfter(
            method=SendMessage(chat_id=OWNER_ID, text="Новая заявка"),
            message="flood",
            retry_after=5,
        ),
    )
