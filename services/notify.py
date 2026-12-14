"""Рассылка владельцам и админам: одно и то же сообщение каждому в личку."""

from __future__ import annotations

import logging
from collections.abc import Sequence

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest
from aiogram.types import InlineKeyboardMarkup, InputMediaPhoto
from sqlalchemy.ext.asyncio import AsyncSession

from config import settings
from repositories.admins import AdminRepository

logger = logging.getLogger(__name__)

# Подпись к фото в Telegram — не длиннее 1024, в одном альбоме — не больше 10 фото.
_CAPTION_LIMIT = 1024
_ALBUM_LIMIT = 10
# У альбома нет клавиатуры: кнопки уходят следующим сообщением.
_ALBUM_BUTTONS = "Продажа или отмена."


class StaffNotifier:
    """Получатели — OWNER_IDS и таблица admins. Сессию не коммитит."""

    def __init__(self, bot: Bot, session: AsyncSession) -> None:
        self._bot = bot
        self._session = session

    async def recipients(self) -> list[int]:
        """Уникальные id: сначала владельцы, затем админы в порядке добавления."""
        ordered: list[int] = []
        seen: set[int] = set()
        admin_ids = await AdminRepository(self._session).ids()
        for telegram_id in (*settings.owner_ids, *admin_ids):
            if telegram_id in seen:
                continue
            seen.add(telegram_id)
            ordered.append(telegram_id)
        return ordered

    async def send(
        self,
        text: str,
        markup: InlineKeyboardMarkup | None = None,
        photos: Sequence[str] | None = None,
    ) -> list[tuple[int, int, str]]:
        """Шлёт текст, одно фото или альбом каждому из recipients.

        Любой сбой Telegram у одного получателя не мешает остальным.
        TelegramBadRequest на фото или альбоме — тому же получателю уходит текст.
        Возвращает только доставленное: (chat_id, message_id, kind).
        kind — text, photo или album. У альбома с кнопками в списке сообщение с кнопками.
        """
        file_ids = list(photos or [])[:_ALBUM_LIMIT]
        delivered: list[tuple[int, int, str]] = []
        for chat_id in await self.recipients():
            try:
                message_id, kind = await self._send_one(chat_id, text, markup, file_ids)
            except TelegramAPIError as exc:
                logger.warning("Карточка для %s не доставлена: %s", chat_id, exc)
                continue
            delivered.append((chat_id, message_id, kind))
        return delivered

    async def _send_one(
        self,
        chat_id: int,
        text: str,
        markup: InlineKeyboardMarkup | None,
        file_ids: list[str],
    ) -> tuple[int, str]:
        if len(file_ids) > 1:
            try:
                caption = text[:_CAPTION_LIMIT]
                media = [
                    InputMediaPhoto(media=file_id, caption=caption if index == 0 else None)
                    for index, file_id in enumerate(file_ids)
                ]
                album = await self._bot.send_media_group(chat_id, media)
            except TelegramBadRequest:
                return await self._send_text(chat_id, text, markup)
            if markup is None:
                return album[0].message_id, "album"
            sent = await self._bot.send_message(chat_id, _ALBUM_BUTTONS, reply_markup=markup)
            return sent.message_id, "text"
        if len(file_ids) == 1:
            try:
                sent = await self._bot.send_photo(
                    chat_id,
                    file_ids[0],
                    caption=text[:_CAPTION_LIMIT],
                    reply_markup=markup,
                )
            except TelegramBadRequest:
                return await self._send_text(chat_id, text, markup)
            return sent.message_id, "photo"
        return await self._send_text(chat_id, text, markup)

    async def _send_text(
        self,
        chat_id: int,
        text: str,
        markup: InlineKeyboardMarkup | None,
    ) -> tuple[int, str]:
        sent = await self._bot.send_message(chat_id, text, reply_markup=markup)
        return sent.message_id, "text"
