"""Клавиатуры и тексты отзывов. Все колбэки — ReviewCB, префикс rev.

action:
prev, next — соседняя страница, item_id = номер с нуля; на краях номер не меняется;
noop — счётчик «N/M», нажатие ничего не делает;
write — «Оставить отзыв»;
home — «В главное меню»;
rate — оценка, item_id от 1 до 5;
send — отправить на публикацию;
approved, rejected — модерация, item_id = id отзыва. Статус совпадает с ReviewRepository.moderate.
"""

from __future__ import annotations

import html
from datetime import datetime, timezone

from aiogram.filters.callback_data import CallbackData
from aiogram.types import InlineKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder

from config import settings
from db.shop_models import Review
from keyboards.callbacks import ShopCB

_HOME = "🏠 В главное меню"


class ReviewCB(CallbackData, prefix="rev"):
    action: str
    item_id: int = 0


def _home(builder: InlineKeyboardBuilder) -> None:
    builder.button(text=_HOME, callback_data=ReviewCB(action="home").pack())


def _neighbor_page(page: int, total: int, step: int) -> int:
    """Соседний номер. За первой и последней страницей остаётся на месте, как колода б/у."""
    last = total - 1
    current = page
    if current < 0:
        current = 0
    elif current > last:
        current = last
    moved = current + step
    if moved < 0 or moved > last:
        return current
    return moved


def reviews_carousel_kb(page: int, total: int) -> InlineKeyboardMarkup:
    """Листание опубликованных, «Оставить отзыв» и выход в меню.

    Стрелки есть, только если отзывов больше одного. «‹» на первой и «›»
    на последней не зацикливают карусель.
    """
    builder = InlineKeyboardBuilder()
    if total > 1:
        builder.button(
            text="‹",
            callback_data=ReviewCB(action="prev", item_id=_neighbor_page(page, total, -1)).pack(),
        )
        builder.button(
            text=f"{page + 1}/{total}",
            callback_data=ReviewCB(action="noop", item_id=page).pack(),
        )
        builder.button(
            text="›",
            callback_data=ReviewCB(action="next", item_id=_neighbor_page(page, total, 1)).pack(),
        )
    builder.button(text="✍️ Оставить отзыв", callback_data=ReviewCB(action="write").pack())
    _home(builder)
    builder.adjust(3, 1, 1) if total > 1 else builder.adjust(1)
    return builder.as_markup()


def review_rating_kb() -> InlineKeyboardMarkup:
    """Оценки 1–5 в один ряд и выход в меню."""
    builder = InlineKeyboardBuilder()
    for rating in range(1, 6):
        builder.button(
            text=f"{rating} ⭐",
            callback_data=ReviewCB(action="rate", item_id=rating).pack(),
        )
    _home(builder)
    builder.adjust(5, 1)
    return builder.as_markup()


def review_step_cancel_kb() -> InlineKeyboardMarkup:
    """Выход в меню на шагах фото и текста."""
    builder = InlineKeyboardBuilder()
    _home(builder)
    builder.adjust(1)
    return builder.as_markup()


def review_confirm_kb() -> InlineKeyboardMarkup:
    """«Отправить на публикацию» и выход в меню."""
    builder = InlineKeyboardBuilder()
    builder.button(
        text="✅ Отправить на публикацию",
        callback_data=ReviewCB(action="send").pack(),
    )
    _home(builder)
    builder.adjust(1)
    return builder.as_markup()


def review_moderation_kb(
    review_id: int,
    back_to_orders: bool = False,
) -> InlineKeyboardMarkup:
    """«Опубликовать» и «Отклонить» на карточке модерации. Кнопки в один ряд, как у заявки.

    back_to_orders=True добавляет нижний ряд « Заявки» — тот же текст и
    ShopCB(action="orders"), что у карточки из списка заявок.
    """
    builder = InlineKeyboardBuilder()
    builder.button(
        text="✅ Опубликовать",
        callback_data=ReviewCB(action="approved", item_id=review_id).pack(),
    )
    builder.button(
        text="❌ Отклонить",
        callback_data=ReviewCB(action="rejected", item_id=review_id).pack(),
    )
    if not back_to_orders:
        builder.adjust(2)
        return builder.as_markup()
    builder.button(
        text="« Заявки",
        callback_data=ShopCB(action="orders").pack(),
    )
    builder.adjust(2, 1)
    return builder.as_markup()


def _as_shop(value: datetime) -> datetime:
    """Наивное время из базы — UTC, как в штампах заявок. На экране — settings.tz."""
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(settings.tz)


def _nick(username: str | None) -> str | None:
    if not username:
        return None
    nick = username.strip().lstrip("@")
    return nick or None


def format_public_review(review: Review) -> str:
    """Карточка покупателю: звёзды, имя без ника, дата и текст. parse_mode HTML."""
    stars = "⭐" * review.rating
    name = html.escape(review.author_name.strip())
    when = _as_shop(review.created_at).strftime("%d.%m.%Y")
    body = html.escape(review.text.strip())
    lines = [stars, f"<b>{name}</b>", when]
    if body:
        lines.extend(["", body])
    return "\n".join(lines)


def format_moderation_review(
    review: Review,
    username: str | None = None,
    stamp: str | None = None,
) -> str:
    """Карточка админу и владельцу в разметке заявки.

    Сверху автор, ник (если передан) и ID. Дальше оценка и текст.
    Штамп после модерации дописывается снизу через пустую строку —
    так же NoticeUpdater дописывает «✅ Продано — …» к заявке.
    Чужой текст экранирован под parse_mode HTML.
    """
    name = html.escape(review.author_name.strip())
    nick = _nick(username)
    stars = "⭐" * review.rating
    body = html.escape(review.text.strip())
    lines = ["Отзыв", "", f"Автор: {name}"]
    if nick is not None:
        lines.append(f"Ник: @{html.escape(nick)}")
    lines.append(f"ID: {review.user_id}")
    lines.extend(["", f"Оценка: {stars}"])
    if body:
        lines.extend(["", body])
    text = "\n".join(lines)
    mark = (stamp or "").strip()
    if not mark:
        return text
    return f"{text}\n\n{html.escape(mark)}"
