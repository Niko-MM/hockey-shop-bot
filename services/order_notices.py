"""Отметка закрытия и правка уже отправленных карточек заявки."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timezone

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError

from config import settings
from db.shop_models import ReservationNotice, UsedOrderNotice

# Подпись к фото в Telegram — не длиннее 1024.
_CAPTION_LIMIT = 1024
# album — первое сообщение альбома, у него тоже подпись, не текст.
_CAPTION_KINDS = frozenset({"photo", "album"})

Notice = ReservationNotice | UsedOrderNotice


def closed_stamp(sold: bool, actor_name: str, closed_at: datetime) -> str:
    """«✅ Продано — Иван, 11.12 14:05» или «❌ Отменено — …», время в settings.tz."""
    mark = "✅ Продано" if sold else "❌ Отменено"
    moment = _in_shop_tz(closed_at)
    return f"{mark} — {actor_name}, {moment.strftime('%d.%m %H:%M')}"


def _in_shop_tz(value: datetime) -> datetime:
    """Наивное время из базы — это UTC, как его пишет репозиторий."""
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(settings.tz)


class NoticeUpdater:
    """Правит карточки каталога и б/у. Одинаковое сообщение — один раз."""

    def __init__(self, bot: Bot) -> None:
        self._bot = bot

    async def close(self, notices: Sequence[Notice], stamp: str) -> None:
        seen: set[tuple[int, int]] = set()
        for notice in notices:
            key = (notice.chat_id, notice.message_id)
            if key in seen:
                continue
            seen.add(key)
            await self._edit(notice, stamp)

    async def _edit(self, notice: Notice, stamp: str) -> None:
        caption = notice.kind in _CAPTION_KINDS
        text = _card_text(notice.body, stamp, caption=caption)
        target = {"chat_id": notice.chat_id, "message_id": notice.message_id}
        markup = {"reply_markup": None} if _drops_buttons(notice) else {}
        try:
            if caption:
                await self._bot.edit_message_caption(caption=text, **target, **markup)
            else:
                await self._bot.edit_message_text(text, **target, **markup)
        except (TelegramBadRequest, TelegramForbiddenError):
            return


def _card_text(body: str | None, stamp: str, *, caption: bool) -> str:
    text = f"{body}\n\n{stamp}" if body else stamp
    if not caption or len(text) <= _CAPTION_LIMIT:
        return text
    # Отметка должна остаться: длинное тело подписи режется.
    tail = f"\n\n{stamp}"
    if len(tail) >= _CAPTION_LIMIT:
        return stamp[:_CAPTION_LIMIT]
    head = (body or "")[: _CAPTION_LIMIT - len(tail)].rstrip()
    if not head:
        return stamp[:_CAPTION_LIMIT]
    return f"{head}\n\n{stamp}"


def _drops_buttons(notice: Notice) -> bool:
    """Чек без кнопок не трогаем. У карточки б/у флага нет — кнопки есть всегда."""
    return bool(getattr(notice, "with_buttons", True))
