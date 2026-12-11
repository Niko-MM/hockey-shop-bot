"""Карточка товара: текст, фото модели и сообщение продавцу."""

from __future__ import annotations

from aiogram.exceptions import TelegramBadRequest
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, InputMediaPhoto

from services.catalog.selection import Selection
from services.catalog.steps import empty_text
from services.catalog.stock import StockItem
from services.import_schema import STANDARD
from utils.money import format_money


class ProductCard:
    """Текст витрины, file_id фото модели и заготовка сообщения продавцу.

    text — фирма и модель, поля, сумма за выбранные штуки, количество.
    seller_text уходит в кнопку «Написать продавцу».
    """

    def __init__(self, text: str, photo_file_id: str | None, seller_text: str) -> None:
        self.text = text
        self.photo_file_id = photo_file_id
        self.seller_text = seller_text

    @classmethod
    def from_items(cls, items: list[StockItem], selection: Selection) -> ProductCard:
        """Собирает карточку из партий, которые подходят под выбор.

        Сумма считается по порядку списка: сначала ранние партии, пока не наберётся qty.
        Фото — file_id модели. Поля — в том порядке, в каком их отдал остаток.
        Модель и значение «Стандарт» в текст не попадают.
        """
        chosen = [item for item in items if selection.matches(item)]
        if not chosen:
            return cls(empty_text(selection.section), None, "")
        head = chosen[0]
        title = head.brand_name
        if head.model_name != STANDARD:
            title = f"{head.brand_name} · {head.model_name}"
        lines = [title]
        lines.extend(
            f"{name}: {value}"
            for _value_id, name, value in head.values.values()
            if value != STANDARD
        )
        lines.append(format_money(_total(chosen, selection.qty)))
        body = "\n".join(lines)
        qty = selection.qty
        text = f"{body}\n\nКоличество: {qty}"
        seller_text = (
            f"Здравствуйте! Хочу забронировать {qty} шт.\n\n{body}\nКоличество: {qty}"
        )
        photo = next((item.photo_file_id for item in chosen if item.photo_file_id), None)
        return cls(text, photo, seller_text)


class CardPresenter:
    """Меняет сообщение витрины между текстом и фото.

    Было текстом, а у карточки есть фото — старое сообщение удаляется, фото уходит новым.
    Уже стоит фото этой модели — меняется подпись. Другое фото — кадр через edit_media.
    С фото возвращаемся к вопросу без картинки — старое удаляется и уходит текст.
    Битый file_id (TelegramBadRequest, кроме «message is not modified») — тот же текст.
    """

    async def show(
        self,
        callback: CallbackQuery,
        text: str,
        markup: InlineKeyboardMarkup | None,
        photo: str | None = None,
    ) -> None:
        await callback.answer()
        message = callback.message
        if message is None:
            return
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


async def _replace(message, text: str, markup, photo: str | None) -> None:
    """Удаляет прежнее сообщение и присылает текст или фото в тот же чат."""
    try:
        await message.delete()
    except TelegramBadRequest:
        pass
    if photo:
        await message.answer_photo(photo, caption=text, reply_markup=markup)
        return
    await message.answer(text, reply_markup=markup)
