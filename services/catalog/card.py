"""Карточка товара: текст, фото модели и сообщение продавцу."""

from __future__ import annotations

from collections.abc import Sequence

from aiogram.exceptions import TelegramBadRequest
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, InputMediaPhoto

from services.catalog.display import is_standard, join_visible
from services.catalog.selection import Selection
from services.catalog.steps import empty_text
from services.catalog.stock import StockItem
from utils.money import format_money


class ProductCard:
    """Текст витрины, фото модели и заготовка сообщения продавцу.

    text — фирма и модель, поля, сумма за выбранные штуки, количество.
    photo_file_ids — все снимки первой выбранной позиции, у которой они есть.
    photo_file_id — первый из них, иначе None. Вызов с одним file_id
    собирает кортеж из этого снимка.
    seller_text уходит в кнопку «Написать продавцу».
    """

    def __init__(
        self,
        text: str,
        photo_file_id: str | None,
        seller_text: str,
        photo_file_ids: tuple[str, ...] = (),
    ) -> None:
        self.text = text
        self.seller_text = seller_text
        if photo_file_ids:
            self.photo_file_ids = tuple(photo_file_ids)
            self.photo_file_id = self.photo_file_ids[0]
            return
        self.photo_file_id = photo_file_id
        self.photo_file_ids = (photo_file_id,) if photo_file_id else ()

    @classmethod
    def from_items(cls, items: list[StockItem], selection: Selection) -> ProductCard:
        """Собирает карточку из партий, которые подходят под выбор.

        Сумма считается по порядку списка: сначала ранние партии, пока не наберётся qty.
        Фото — все снимки первой выбранной позиции, у которой они есть.
        Поля — в том порядке, в каком их отдал остаток.
        «Стандарт» у фирмы, модели и значений в текст не попадает.
        Пустой заголовок заменяется именем категории.
        """
        chosen = [item for item in items if selection.matches(item)]
        if not chosen:
            return cls(empty_text(selection.section), None, "")
        head = chosen[0]
        title = join_visible([head.brand_name, head.model_name]) or head.category_name
        lines = [title]
        lines.extend(
            f"{name}: {value}"
            for _value_id, name, value in head.values.values()
            if not is_standard(value)
        )
        lines.append(format_money(_total(chosen, selection.qty)))
        body = "\n".join(lines)
        qty = selection.qty
        text = f"{body}\n\nКоличество: {qty}"
        seller_text = (
            f"Здравствуйте! Хочу забронировать {qty} шт.\n\n{body}\nКоличество: {qty}"
        )
        photos = next((item.photo_file_ids for item in chosen if item.photo_file_ids), ())
        return cls(text, photos[0] if photos else None, seller_text, photos)


class CardPresenter:
    """Меняет сообщение витрины между текстом, одним фото и альбомом.

    Было текстом, а у карточки есть одно фото — старое сообщение удаляется, фото уходит новым.
    Уже стоит фото этой модели — меняется подпись. Другое фото — кадр через edit_media.
    С фото возвращаемся к вопросу без картинки — старое удаляется и уходит текст.
    Битый file_id (TelegramBadRequest, кроме «message is not modified») — тот же текст.
    Два и больше снимка уходят альбомом, текст с кнопками — следующим сообщением.
    Битый альбом остаётся текстом без фото.
    """

    def __init__(self) -> None:
        # Чат → снимки альбома, который этот презентер уже поставил.
        # Витрина передаёт только photos и id прошлого альбома.
        self._album_photos: dict[int, tuple[str, ...]] = {}

    async def show(
        self,
        callback: CallbackQuery,
        text: str,
        markup: InlineKeyboardMarkup | None,
        photo: str | None = None,
        *,
        photos: Sequence[str] = (),
        album: Sequence[int] = (),
    ) -> tuple[int, ...]:
        """Показывает шаг и возвращает id сообщений альбома.

        photos, если переданы, иначе один photo или пусто. album — id прошлого альбома.
        2+ новых снимка: прошлый альбом удаляется (ошибка delete_messages глотается),
        затем send_media_group. Успех — текущее сообщение удаляется, текст с кнопками
        следом. TelegramBadRequest на альбоме — текст без фото, возврат ().
        Те же снимки, что уже стоят в этом чате, и album не пуст — только edit_text,
        без пересылки; возвращаются те же id. 0–1 фото — прежняя логика, возврат ().
        Кэш снимков по чатам: перед записью длиннее 1000 вытесняется самый старый ключ.
        """
        await callback.answer()
        message = callback.message
        if message is None:
            return ()
        file_ids = _file_ids(photo, photos)
        previous = tuple(album)
        chat_id = _chat_id(message)
        if _same_album(self._album_photos, chat_id, file_ids, previous):
            await message.edit_text(text, reply_markup=markup)
            return previous
        if len(file_ids) >= 2:
            await _drop_album(message, previous)
            try:
                sent = await message.bot.send_media_group(
                    message.chat.id,
                    [InputMediaPhoto(media=file_id) for file_id in file_ids],
                )
            except TelegramBadRequest:
                await _show_single(message, text, markup, None)
                return ()
            await _delete_quiet(message)
            await message.answer(text, reply_markup=markup)
            shown = tuple(item.message_id for item in sent)
            if chat_id is not None and shown:
                if len(self._album_photos) > 1000:
                    del self._album_photos[next(iter(self._album_photos))]
                self._album_photos[chat_id] = file_ids
            return shown
        await _drop_album(message, previous)
        if chat_id is not None:
            self._album_photos.pop(chat_id, None)
        await _show_single(message, text, markup, file_ids[0] if file_ids else None)
        return ()


def _same_album(
    remembered: dict[int, tuple[str, ...]],
    chat_id: int | None,
    file_ids: tuple[str, ...],
    previous: tuple[int, ...],
) -> bool:
    """Прошлый альбом ещё передан и снимки те же — пересылать не нужно."""
    if chat_id is None or len(file_ids) < 2 or not previous:
        return False
    return remembered.get(chat_id) == file_ids


def _file_ids(photo: str | None, photos: Sequence[str]) -> tuple[str, ...]:
    """Непустой photos. Иначе один photo или пустой кортеж."""
    if photos:
        return tuple(photos)
    if photo is not None:
        return (photo,)
    return ()


def _chat_id(message) -> int | None:
    chat = getattr(message, "chat", None)
    chat_id = getattr(chat, "id", None)
    if isinstance(chat_id, int):
        return chat_id
    return None


def _total(items: list[StockItem], qty: int) -> int:
    """Сумма в рублях за qty штук. Партии идут по списку, лишние не входят в сумму."""
    left = qty
    total = 0
    for item in items:
        take = min(left, item.free)
        if take <= 0:
            continue
        total += item.price * take
        left -= take
        if left <= 0:
            break
    return total


def _photo_ids(message) -> list[str]:
    photos = getattr(message, "photo", None) or []
    return [photo.file_id for photo in photos if getattr(photo, "file_id", None)]


async def _show_single(message, text: str, markup, photo: str | None) -> None:
    """Прежняя логика одного сообщения: текст, подпись или замена кадра."""
    current = _photo_ids(message)
    if photo:
        try:
            if not current:
                await _replace(message, text, markup, photo)
            elif photo in current:
                await message.edit_caption(caption=text, reply_markup=markup)
            else:
                await message.edit_media(
                    InputMediaPhoto(media=photo, caption=text),
                    reply_markup=markup,
                )
        except TelegramBadRequest as exc:
            if "message is not modified" not in str(exc).lower():
                await _replace(message, text, markup, None)
        return
    if current:
        await _replace(message, text, markup, None)
        return
    await message.edit_text(text, reply_markup=markup)


async def _drop_album(message, album: Sequence[int]) -> None:
    """Удаляет сообщения прошлого альбома. Ошибка Telegram не мешает новому показу."""
    if not album:
        return
    try:
        await message.bot.delete_messages(message.chat.id, list(album))
    except TelegramBadRequest:
        pass


async def _delete_quiet(message) -> None:
    try:
        await message.delete()
    except TelegramBadRequest:
        pass


async def _replace(message, text: str, markup, photo: str | None) -> None:
    """Удаляет прежнее сообщение и присылает текст или фото в тот же чат.

    Битый file_id на фото — тот же текст обычным сообщением.
    """
    await _delete_quiet(message)
    if photo:
        try:
            await message.answer_photo(photo, caption=text, reply_markup=markup)
        except TelegramBadRequest:
            await message.answer(text, reply_markup=markup)
        return
    await message.answer(text, reply_markup=markup)
