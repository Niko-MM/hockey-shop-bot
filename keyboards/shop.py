"""Кнопки персонала: список «Заявки», б/у и бронь каталога. Витрина покупателя — в keyboards.catalog."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timezone

from aiogram.types import InlineKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder

from db.shop_models import Review
from keyboards.callbacks import ShopCB
from keyboards.reviews import ReviewCB
from repositories.orders import OrderView
from services.order_code import order_code

_BUTTON_LIMIT = 64
# При одном created_at каталог остаётся раньше б/у, отзыв — после обеих заявок.
_KIND_RANK = {"shop": 0, "used": 1, "review": 2}


def _stamp(value: datetime) -> datetime:
    """Наивное время из базы — UTC, как в возрасте заявки."""
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _age(created_at: datetime) -> str:
    minutes = max(0, int((datetime.now(timezone.utc) - _stamp(created_at)).total_seconds() // 60))
    if minutes < 60:
        return f"{minutes} мин"
    if minutes < 60 * 24:
        return f"{minutes // 60} ч"
    return f"{minutes // (60 * 24)} д"


def _order_button_text(view: OrderView) -> str:
    """«#0014 · Bauer · Vapor · L · 3 ч». Режется только название."""
    code = order_code(view.key)
    age = _age(view.created_at)
    prefix = f"{code} · "
    suffix = f" · {age}"
    label = f"{prefix}{view.title}{suffix}"
    if len(label) <= _BUTTON_LIMIT:
        return label
    room = _BUTTON_LIMIT - len(prefix) - len(suffix) - 1
    if room < 1:
        return f"{code} · {age}"
    return f"{prefix}{view.title[:room].rstrip()}…{suffix}"


def _review_button_text(review: Review) -> str:
    """«⭐ Отзыв #12 · Максим (5⭐)». Режется только имя."""
    prefix = f"⭐ Отзыв #{review.id} · "
    suffix = f" ({review.rating}⭐)"
    name = review.author_name.strip()
    label = f"{prefix}{name}{suffix}"
    if len(label) <= _BUTTON_LIMIT:
        return label
    room = _BUTTON_LIMIT - len(prefix) - len(suffix) - 1
    if room < 1:
        return f"⭐ Отзыв #{review.id}"[:_BUTTON_LIMIT]
    return f"{prefix}{name[:room].rstrip()}…{suffix}"


def orders_list_keyboard(
    views: Sequence[OrderView],
    pending_reviews: Sequence[Review] = (),
) -> InlineKeyboardMarkup | None:
    """Список «Заявки»: каталог, б/у и отзывы pending одной колонкой.

    Старые сверху — так же, как очередь в OrdersRepository.waiting.
    Отзыв открывается ReviewCB(action="open", item_id=id).
    Пагинации нет: лимит задаёт вызывающий код. «« Заявки» живёт на карточке.
    Пустые списки — None.
    """
    rows: list[tuple[datetime, int, int, str, str]] = []
    for view in views:
        action = "uo_open" if view.kind == "used" else "rsv_open"
        rows.append(
            (
                _stamp(view.created_at),
                _KIND_RANK[view.kind],
                view.order_id,
                _order_button_text(view),
                ShopCB(action=action, item_id=view.order_id).pack(),
            )
        )
    for review in pending_reviews:
        rows.append(
            (
                _stamp(review.created_at),
                _KIND_RANK["review"],
                review.id,
                _review_button_text(review),
                ReviewCB(action="open", item_id=review.id).pack(),
            )
        )
    if not rows:
        return None
    rows.sort(key=lambda item: (item[0], item[1], item[2]))
    builder = InlineKeyboardBuilder()
    for _created_at, _rank, _item_id, text, callback_data in rows:
        builder.button(text=text, callback_data=callback_data)
    builder.adjust(1)
    return builder.as_markup()


def _orders_back(builder: InlineKeyboardBuilder, back: bool) -> None:
    """Второй ряд «« Заявки» только у карточки, открытой из списка."""
    if not back:
        builder.adjust(2)
        return
    builder.button(
        text="« Заявки",
        callback_data=ShopCB(action="orders").pack(),
    )
    builder.adjust(2, 1)


def used_admin_keyboard(order_id: int, back: bool = False) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(
        text="Продажа",
        callback_data=ShopCB(action="uo_sale", item_id=order_id).pack(),
    )
    builder.button(
        text="Отмена",
        callback_data=ShopCB(action="uo_cancel", item_id=order_id).pack(),
    )
    _orders_back(builder, back)
    return builder.as_markup()


def reservation_admin_keyboard(
    reservation_id: int, back: bool = False
) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(
        text="Продажа",
        callback_data=ShopCB(action="sale", item_id=reservation_id).pack(),
    )
    builder.button(
        text="Отмена",
        callback_data=ShopCB(action="cancel", item_id=reservation_id).pack(),
    )
    _orders_back(builder, back)
    return builder.as_markup()
