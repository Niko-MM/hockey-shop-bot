"""Одно сообщение карточки: текст или фото с подписью.

Правка Telegram не превращает текст в фото и обратно. Кадр фото-сообщения
меняется через edit_media. Какой file_id сейчас стоит, передаёт вызывающий:
из message.photo Telegram возвращает другой id.
"""

from __future__ import annotations

from collections.abc import Awaitable
from dataclasses import dataclass

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import InlineKeyboardMarkup, InputMediaPhoto, Message


@dataclass(frozen=True)
class Shown:
    """Сообщение на экране. photo — file_id, который поставили; None — текст."""

    message_id: int
    photo: str | None


class ConfigScreen:
    """Показывает карточку и возвращает, какое сообщение теперь на экране."""

    async def send(
        self,
        bot: Bot,
        chat_id: int,
        text: str,
        photo: str | None,
        markup: InlineKeyboardMarkup | None,
    ) -> Shown:
        """Новое сообщение. Битый file_id фото становится обычным текстом."""
        if photo is not None:
            try:
                sent = await bot.send_photo(
                    chat_id,
                    photo,
                    caption=text,
                    reply_markup=markup,
                )
            except TelegramBadRequest:
                sent = await bot.send_message(chat_id, text, reply_markup=markup)
                return Shown(sent.message_id, None)
            return Shown(sent.message_id, photo)
        sent = await bot.send_message(chat_id, text, reply_markup=markup)
        return Shown(sent.message_id, None)

    async def show(
        self,
        message: Message,
        text: str,
        photo: str | None,
        markup: InlineKeyboardMarkup | None,
        current_photo: str | None,
    ) -> Shown:
        """Правит карточку или заменяет её, если вид сообщения другой.

        Текст остаётся edit_text, тот же кадр — edit_caption, другой кадр —
        edit_media. Переход между текстом и фото: сначала новое сообщение,
        потом удаление старого. «message is not modified» оставляет тот же
        id и current_photo. parse_mode не задаётся: текст карточки обычный.
        """
        if not message.photo and photo is None:
            return await self._edit(
                message,
                message.edit_text(text, reply_markup=markup),
                text,
                None,
                markup,
                current_photo,
            )
        if message.photo and photo is not None and photo == current_photo:
            return await self._edit(
                message,
                message.edit_caption(caption=text, reply_markup=markup),
                text,
                photo,
                markup,
                current_photo,
            )
        if message.photo and photo is not None and photo != current_photo:
            return await self._change_frame(message, text, photo, markup, current_photo)
        return await self._replace(message, text, photo, markup)

    async def _edit(
        self,
        message: Message,
        pending: Awaitable[object],
        text: str,
        photo: str | None,
        markup: InlineKeyboardMarkup | None,
        current_photo: str | None,
    ) -> Shown:
        """edit_text или edit_caption. Чужую ошибку закрывает новое сообщение."""
        try:
            await pending
        except TelegramBadRequest as exc:
            if _not_modified(exc):
                return Shown(message.message_id, current_photo)
            return await self.send(_bot(message), message.chat.id, text, photo, markup)
        return Shown(message.message_id, photo)

    async def _change_frame(
        self,
        message: Message,
        text: str,
        photo: str,
        markup: InlineKeyboardMarkup | None,
        current_photo: str | None,
    ) -> Shown:
        """Другой кадр в том же фото-сообщении. Битый file_id сменяет карточку на текст."""
        try:
            await message.edit_media(
                InputMediaPhoto(media=photo, caption=text),
                reply_markup=markup,
            )
        except TelegramBadRequest as exc:
            if _not_modified(exc):
                return Shown(message.message_id, current_photo)
            return await self._replace(message, text, None, markup)
        return Shown(message.message_id, photo)

    async def _replace(
        self,
        message: Message,
        text: str,
        photo: str | None,
        markup: InlineKeyboardMarkup | None,
    ) -> Shown:
        """Сначала новое сообщение, затем удаление старого. Ошибку удаления глотает."""
        shown = await self.send(_bot(message), message.chat.id, text, photo, markup)
        try:
            await message.delete()
        except TelegramBadRequest:
            pass
        return shown


def _bot(message: Message) -> Bot:
    bot = message.bot
    if bot is None:
        raise RuntimeError("Сообщение не привязано к боту")
    return bot


def _not_modified(exc: TelegramBadRequest) -> bool:
    return "message is not modified" in str(exc).lower()
