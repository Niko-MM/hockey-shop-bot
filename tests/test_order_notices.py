from datetime import datetime, timezone

import pytest
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.methods import SendMessage

from config import settings
from db.shop_models import ReservationNotice, UsedOrderNotice
from services.order_notices import NoticeUpdater, closed_stamp

_MISSING = object()
_STAMP = "✅ Продано — Иван, 11.12 14:05"


class _Bot:
    """Бот без сети: запоминает правки и может отказать одной карточке."""

    def __init__(self, errors: dict[tuple[int, int], str] | None = None) -> None:
        self.errors = errors or {}
        self.calls: list[tuple[object, ...]] = []

    def _fail(self, chat_id: int, message_id: int, text: str) -> None:
        kind = self.errors.get((chat_id, message_id))
        method = SendMessage(chat_id=chat_id, text=text)
        if kind == "forbidden":
            raise TelegramForbiddenError(
                method=method,
                message="Forbidden: bot was blocked by the user",
            )
        if kind == "bad":
            raise TelegramBadRequest(
                method=method,
                message="Bad Request: message to edit not found",
            )

    async def edit_message_caption(
        self,
        *,
        chat_id: int,
        message_id: int,
        caption: str,
        reply_markup=_MISSING,
    ) -> None:
        self._fail(chat_id, message_id, caption)
        self.calls.append(("caption", chat_id, message_id, caption, reply_markup))

    async def edit_message_text(
        self,
        text: str,
        *,
        chat_id: int,
        message_id: int,
        reply_markup=_MISSING,
    ) -> None:
        self._fail(chat_id, message_id, text)
        self.calls.append(("text", chat_id, message_id, text, reply_markup))


def _reservation(**kwargs) -> ReservationNotice:
    data = dict(
        reservation_id=1,
        chat_id=10,
        message_id=20,
        with_buttons=True,
        body="Клюшка Bauer",
        kind="text",
    )
    data.update(kwargs)
    return ReservationNotice(**data)


def _used(**kwargs) -> UsedOrderNotice:
    data = dict(
        stick_id=1,
        order_id=1,
        chat_id=10,
        message_id=20,
        kind="text",
        body="Заявка на б/у",
    )
    data.update(kwargs)
    return UsedOrderNotice(**data)


def test_closed_stamp_uses_settings_tz(monkeypatch):
    """11:05 UTC — 14:05 в Москве. Наивное время из базы тоже считается UTC."""
    monkeypatch.setattr(settings, "shop_tz", "Europe/Moscow")
    closed_at = datetime(2026, 12, 11, 11, 5, tzinfo=timezone.utc)

    assert closed_stamp(True, "Иван", closed_at) == "✅ Продано — Иван, 11.12 14:05"
    assert closed_stamp(False, "Иван", closed_at) == "❌ Отменено — Иван, 11.12 14:05"
    assert closed_stamp(True, "Иван", datetime(2026, 12, 11, 11, 5)) == (
        "✅ Продано — Иван, 11.12 14:05"
    )

    monkeypatch.setattr(settings, "shop_tz", "UTC")
    assert closed_stamp(True, "Иван", closed_at) == "✅ Продано — Иван, 11.12 11:05"


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["photo", "album"])
async def test_close_caption_kind_edits_caption(kind: str):
    notice = _reservation(kind=kind, with_buttons=True)
    bot = _Bot()

    await NoticeUpdater(bot).close([notice], _STAMP)

    assert bot.calls == [
        ("caption", 10, 20, f"Клюшка Bauer\n\n{_STAMP}", None),
    ]


@pytest.mark.asyncio
async def test_close_text_edits_message_text():
    notice = _used(kind="text", chat_id=7, message_id=8, body="Заявка на б/у")
    bot = _Bot()

    await NoticeUpdater(bot).close([notice], _STAMP)

    assert bot.calls == [
        ("text", 7, 8, f"Заявка на б/у\n\n{_STAMP}", None),
    ]


@pytest.mark.asyncio
async def test_close_without_body_sends_stamp_only():
    notice = _reservation(body=None, kind="text", with_buttons=False)
    bot = _Bot()

    await NoticeUpdater(bot).close([notice], _STAMP)

    assert bot.calls == [("text", 10, 20, _STAMP, _MISSING)]


@pytest.mark.asyncio
async def test_close_drops_buttons_only_for_with_buttons():
    receipt = _reservation(
        chat_id=1,
        message_id=1,
        kind="text",
        body="Чек",
        with_buttons=False,
    )
    admin = _reservation(
        reservation_id=2,
        chat_id=2,
        message_id=2,
        kind="text",
        body="Админу",
        with_buttons=True,
    )
    used = _used(chat_id=3, message_id=3, kind="photo", body="Б/у")
    bot = _Bot()

    await NoticeUpdater(bot).close([receipt, admin, used], _STAMP)

    assert bot.calls == [
        ("text", 1, 1, f"Чек\n\n{_STAMP}", _MISSING),
        ("text", 2, 2, f"Админу\n\n{_STAMP}", None),
        ("caption", 3, 3, f"Б/у\n\n{_STAMP}", None),
    ]


@pytest.mark.asyncio
async def test_close_edits_duplicate_message_once():
    first = _reservation(chat_id=1, message_id=5, body="первая", kind="text")
    again = _reservation(
        reservation_id=2,
        chat_id=1,
        message_id=5,
        body="вторая",
        kind="photo",
    )
    other = _used(chat_id=1, message_id=6, body="другая", kind="text")
    bot = _Bot()

    await NoticeUpdater(bot).close([first, again, other], _STAMP)

    assert [(call[0], call[1], call[2], call[3]) for call in bot.calls] == [
        ("text", 1, 5, f"первая\n\n{_STAMP}"),
        ("text", 1, 6, f"другая\n\n{_STAMP}"),
    ]


@pytest.mark.asyncio
async def test_close_updates_rest_when_one_card_fails():
    ok_photo = _reservation(chat_id=1, message_id=1, kind="photo", body="один")
    forbidden = _reservation(chat_id=2, message_id=2, kind="text", body="два")
    bad = _used(chat_id=3, message_id=3, kind="text", body="три")
    ok_text = _reservation(
        reservation_id=4,
        chat_id=4,
        message_id=4,
        kind="text",
        body="четыре",
        with_buttons=False,
    )
    bot = _Bot(errors={(2, 2): "forbidden", (3, 3): "bad"})

    await NoticeUpdater(bot).close([ok_photo, forbidden, bad, ok_text], _STAMP)

    assert bot.calls == [
        ("caption", 1, 1, f"один\n\n{_STAMP}", None),
        ("text", 4, 4, f"четыре\n\n{_STAMP}", _MISSING),
    ]


@pytest.mark.asyncio
async def test_close_caption_keeps_stamp_within_limit():
    body = "я" * 1000
    notice = _reservation(kind="photo", body=body)
    bot = _Bot()

    await NoticeUpdater(bot).close([notice], _STAMP)

    caption = bot.calls[0][3]
    assert isinstance(caption, str)
    assert len(caption) <= 1024
    assert caption.endswith(_STAMP)
    assert caption.startswith("я")
