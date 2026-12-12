"""Экран «Заявки»: каталог, б/у и ожидающие отзывы в одном списке для владельца и админа."""

from datetime import datetime, timezone
from decimal import Decimal

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, InputMediaPhoto, Message
from sqlalchemy.ext.asyncio import AsyncSession

from db.shop_models import ReservationStatus, ShopReservation
from keyboards.callbacks import ShopCB
from keyboards.menu import BTN_ORDERS
from keyboards.reviews import ReviewCB, format_moderation_review, review_moderation_kb
from keyboards.shop import orders_list_keyboard, reservation_admin_keyboard
from repositories.orders import OrderView, OrdersRepository
from repositories.reviews import ReviewRepository
from services.order_code import order_code
from services.order_notices import NoticeUpdater, closed_stamp
from utils.access import IsStaff
from utils.money import format_money

router = Router()
_is_staff = IsStaff()
router.message.filter(_is_staff)
router.callback_query.filter(_is_staff)

_ORDERS_LIMIT = 50
# Подпись к фото — не длиннее 1024, в альбоме — не больше 10. Как у карточки модерации.
_CAPTION_LIMIT = 1024
_MESSAGE_LIMIT = 4096
_ALBUM_LIMIT = 10
# У альбома нет клавиатуры. Короткая строка с кнопками — то, что правит штамп,
# как «Опубликовать или отклонить.» у рассылки отзыва.
_ALBUM_BUTTONS = "Опубликовать или отклонить."
# (chat_id, message_id сообщения с кнопками) → кадры альбома.
# «« Заявки» приходит с текста, не с альбома, поэтому кадры стираем отдельно.
_REVIEW_ALBUMS: dict[tuple[int, int], list[int]] = {}


def _age(created_at: datetime) -> str:
    if created_at.tzinfo is None:
        created_at = created_at.replace(tzinfo=timezone.utc)
    minutes = max(0, int((datetime.now(timezone.utc) - created_at).total_seconds() // 60))
    if minutes < 60:
        return f"{minutes} мин"
    if minutes < 60 * 24:
        return f"{minutes // 60} ч"
    return f"{minutes // (60 * 24)} д"


def _orders_header(order_count: int, review_count: int) -> str:
    """Сколько ждёт обработки. Без отзывов строка та же, что была у одних заявок."""
    if review_count <= 0:
        text = f"Заявок: {order_count}"
        if order_count > _ORDERS_LIMIT:
            return f"{text}. Показаны первые {_ORDERS_LIMIT}, старые сверху."
        return f"{text}. Старые сверху."
    parts: list[str] = []
    if order_count:
        parts.append(f"Заявок: {order_count}")
    parts.append(f"Отзывов: {review_count}" if not parts else f"отзывов: {review_count}")
    text = ", ".join(parts)
    if order_count > _ORDERS_LIMIT:
        return f"{text}. Показаны первые {_ORDERS_LIMIT} заявок, старые сверху."
    return f"{text}. Старые сверху."


async def _orders_screen(session: AsyncSession) -> tuple[str, InlineKeyboardMarkup | None]:
    views = await OrdersRepository(session).waiting()
    reviews = ReviewRepository(session)
    review_count = await reviews.count_pending()
    pending_reviews = await reviews.list_pending(limit=_ORDERS_LIMIT)
    if not views and not pending_reviews:
        return "Заявок нет.", None
    markup = orders_list_keyboard(views[:_ORDERS_LIMIT], pending_reviews=pending_reviews)
    return _orders_header(len(views), review_count), markup


def _order_number(reservation: ShopReservation, view: OrderView | None) -> int:
    if view is not None:
        return view.key
    if reservation.order_no is not None:
        return reservation.order_no
    return reservation.id


def _card_text(reservation: ShopReservation, view: OrderView | None) -> str:
    created_at = view.created_at if view is not None else reservation.created_at
    code = order_code(_order_number(reservation, view))
    lines = [f"{code} · ждёт {_age(created_at)}", ""]
    if view is not None:
        lines.extend([f"Покупатель: {view.customer_label}", "", view.title, ""])
        quantity = view.quantity
        amount = view.amount
    else:
        quantity = reservation.quantity
        amount = Decimal(reservation.unit_price) * reservation.quantity
    lines.append(f"Количество: {quantity}")
    lines.append(f"Сумма: {format_money(amount)}")
    return "\n".join(lines)


async def _show_text(
    message: Message,
    text: str,
    markup: InlineKeyboardMarkup | None,
) -> Message:
    try:
        edited = await message.edit_text(text, reply_markup=markup)
    except TelegramBadRequest as exc:
        if "message is not modified" in str(exc).lower():
            return message
        return await message.answer(text, reply_markup=markup)
    return edited if isinstance(edited, Message) else message


async def _stamp_pressed(message: Message | None, stamp: str) -> None:
    """Отметка на нажатой карточке. Повтор той же правки из NoticeUpdater — не ошибка."""
    if not isinstance(message, Message):
        return
    photo = bool(message.photo)
    current_text = (message.caption if photo else message.text) or ""
    text = f"{current_text}\n\n{stamp}"
    try:
        if photo:
            await message.edit_caption(caption=text, reply_markup=None)
        else:
            await message.edit_text(text, reply_markup=None)
    except TelegramBadRequest:
        return


def _clip(text: str) -> str:
    if len(text) <= _MESSAGE_LIMIT:
        return text
    return text[: _MESSAGE_LIMIT - 1].rstrip() + "…"


def _remember_review_album(chat_id: int, anchor_id: int, frame_ids: list[int]) -> None:
    if frame_ids:
        _REVIEW_ALBUMS[(chat_id, anchor_id)] = frame_ids
        if len(_REVIEW_ALBUMS) > 200:
            del _REVIEW_ALBUMS[next(iter(_REVIEW_ALBUMS))]


async def _drop_review_album(bot: Bot, message: Message) -> None:
    """Стирает кадры альбома этой карточки отзыва.

    Кнопки висят на следующем сообщении, как у рассылки на модерацию.
    «« Заявки» приходит с него, поэтому кадры помним отдельно.
    Одиночное фото с кнопками на нём удаляет ветка message.photo.
    Ошибка Telegram не мешает показать список.
    """
    frame_ids = _REVIEW_ALBUMS.pop((message.chat.id, message.message_id), [])
    if not frame_ids:
        return
    try:
        await bot.delete_messages(message.chat.id, frame_ids)
    except TelegramBadRequest:
        for message_id in frame_ids:
            try:
                await bot.delete_message(message.chat.id, message_id)
            except TelegramBadRequest:
                pass


async def _show_html(
    message: Message,
    text: str,
    markup: InlineKeyboardMarkup,
) -> None:
    body = _clip(text)
    try:
        await message.edit_text(body, reply_markup=markup, parse_mode="HTML")
    except TelegramBadRequest as exc:
        if "message is not modified" in str(exc).lower():
            return
        await message.answer(body, reply_markup=markup, parse_mode="HTML")


async def _deliver_review_card(
    bot: Bot,
    chat_id: int,
    text: str,
    markup: InlineKeyboardMarkup,
    file_ids: list[str],
) -> None:
    """Карточка в том же виде, что рассылка на модерацию.

    Одно фото и текст влезает в подпись — кнопки на фото: штамп правит caption.
    Альбом — кнопки на следующем тексте: штамп правит это сообщение и снимает клавиатуру.
    Битый file_id не роняет экран — остаётся текст.
    """
    ids = file_ids[:_ALBUM_LIMIT]
    if len(ids) > 1:
        await _deliver_review_album(bot, chat_id, text, markup, ids)
        return
    if len(ids) == 1:
        await _deliver_review_photo(bot, chat_id, text, markup, ids[0])
        return
    await bot.send_message(chat_id, _clip(text), reply_markup=markup, parse_mode="HTML")


async def _deliver_review_photo(
    bot: Bot,
    chat_id: int,
    text: str,
    markup: InlineKeyboardMarkup,
    file_id: str,
) -> None:
    if len(text) <= _CAPTION_LIMIT:
        try:
            await bot.send_photo(
                chat_id,
                file_id,
                caption=text,
                reply_markup=markup,
                parse_mode="HTML",
            )
        except TelegramBadRequest:
            await bot.send_message(chat_id, _clip(text), reply_markup=markup, parse_mode="HTML")
        return
    frame_id: int | None = None
    try:
        sent_photo = await bot.send_photo(chat_id, file_id)
        frame_id = sent_photo.message_id
    except TelegramBadRequest:
        pass
    sent = await bot.send_message(chat_id, _clip(text), reply_markup=markup, parse_mode="HTML")
    if frame_id is not None:
        _remember_review_album(chat_id, sent.message_id, [frame_id])


async def _deliver_review_album(
    bot: Bot,
    chat_id: int,
    text: str,
    markup: InlineKeyboardMarkup,
    file_ids: list[str],
) -> None:
    caption = text[:_CAPTION_LIMIT]
    media = [
        InputMediaPhoto(
            media=file_id,
            caption=caption if index == 0 else None,
            parse_mode="HTML" if index == 0 else None,
        )
        for index, file_id in enumerate(file_ids)
    ]
    try:
        sent_group = await bot.send_media_group(chat_id, media)
    except TelegramBadRequest:
        await bot.send_message(chat_id, _clip(text), reply_markup=markup, parse_mode="HTML")
        return
    if len(text) <= _CAPTION_LIMIT:
        sent = await bot.send_message(chat_id, _ALBUM_BUTTONS, reply_markup=markup)
    else:
        sent = await bot.send_message(
            chat_id, _clip(text), reply_markup=markup, parse_mode="HTML"
        )
    _remember_review_album(chat_id, sent.message_id, [item.message_id for item in sent_group])


async def _open_review_card(
    message: Message,
    text: str,
    markup: InlineKeyboardMarkup,
    file_ids: list[str],
) -> None:
    if not file_ids:
        await _show_html(message, text, markup)
        return
    try:
        await message.delete()
    except TelegramBadRequest:
        pass
    await _deliver_review_card(message.bot, message.chat.id, text, markup, file_ids)


@router.message(F.text == BTN_ORDERS)
async def open_orders(message: Message, state: FSMContext, session: AsyncSession) -> None:
    await state.clear()
    text, markup = await _orders_screen(session)
    await message.answer(text, reply_markup=markup)


@router.callback_query(ShopCB.filter(F.action == "orders"))
async def show_orders(callback: CallbackQuery, session: AsyncSession) -> None:
    """«« Заявки» с карточки. Фото удаляется, список приходит новым сообщением.

    Альбом отзыва висит отдельными кадрами: их стираем, текст с кнопками
    становится списком. Так же одиночный снимок без подписи, если текст
    не влез в caption.
    """
    text, markup = await _orders_screen(session)
    await callback.answer()
    message = callback.message
    if isinstance(message, Message):
        await _drop_review_album(callback.bot, message)
        if message.photo:
            try:
                await message.delete()
            except TelegramBadRequest:
                pass
            await message.answer(text, reply_markup=markup)
            return
        await _show_text(message, text, markup)
        return
    if callback.from_user is not None:
        await callback.bot.send_message(callback.from_user.id, text, reply_markup=markup)


@router.callback_query(ReviewCB.filter(F.action == "open"), IsStaff())
async def open_pending_review(
    callback: CallbackQuery,
    callback_data: ReviewCB,
    session: AsyncSession,
) -> None:
    """Карточка ожидающего отзыва из списка «Заявки»."""
    review = await ReviewRepository(session).get_by_id(callback_data.item_id)
    message = callback.message
    if review is None or review.status != "pending":
        await callback.answer("Отзыв уже обработан", show_alert=True)
        text, markup = await _orders_screen(session)
        if isinstance(message, Message):
            await _show_text(message, text, markup)
            return
        if callback.from_user is not None:
            await callback.bot.send_message(callback.from_user.id, text, reply_markup=markup)
        return
    await callback.answer()
    card = format_moderation_review(review)
    buttons = review_moderation_kb(review.id, back_to_orders=True)
    file_ids = [photo.file_id for photo in review.photos][:_ALBUM_LIMIT]
    if isinstance(message, Message):
        await _open_review_card(message, card, buttons, file_ids)
        return
    if callback.from_user is not None:
        await _deliver_review_card(
            callback.bot,
            callback.from_user.id,
            card,
            buttons,
            file_ids,
        )


@router.callback_query(ShopCB.filter(F.action == "rsv_open"))
async def open_reservation(
    callback: CallbackQuery,
    callback_data: ShopCB,
    session: AsyncSession,
) -> None:
    reservation = await session.get(ShopReservation, callback_data.item_id)
    message = callback.message
    if reservation is None or reservation.status != ReservationStatus.WAITING:
        await callback.answer("Бронь уже закрыта", show_alert=True)
        if isinstance(message, Message):
            text, markup = await _orders_screen(session)
            await _show_text(message, text, markup)
        return
    views = await OrdersRepository(session).waiting()
    view = next(
        (item for item in views if item.kind == "shop" and item.order_id == reservation.id),
        None,
    )
    await callback.answer()
    text = _card_text(reservation, view)
    markup = reservation_admin_keyboard(reservation.id, back=True)
    if isinstance(message, Message):
        if view is not None and view.photo_file_id:
            try:
                await message.delete()
            except TelegramBadRequest:
                pass
            try:
                await message.answer_photo(
                    view.photo_file_id,
                    caption=text,
                    reply_markup=markup,
                )
            except TelegramBadRequest:
                await message.answer(text, reply_markup=markup)
            return
        await _show_text(message, text, markup)
        return
    if callback.from_user is not None:
        await callback.bot.send_message(
            callback.from_user.id,
            text,
            reply_markup=markup,
        )


@router.callback_query(ShopCB.filter(F.action.in_({"sale", "cancel"})))
async def close_reservation(
    callback: CallbackQuery,
    callback_data: ShopCB,
    session: AsyncSession,
) -> None:
    """Продано или отмена. Доступ проверяет IsStaff на роутере, не админ канала."""
    user = callback.from_user
    if user is None:
        return
    sold = callback_data.action == "sale"
    res = await OrdersRepository(session).close_reservation(
        callback_data.item_id,
        sold=sold,
        closed_by=user.id,
    )
    if res.already_closed or res.closed_at is None:
        await callback.answer("Бронь уже закрыта", show_alert=True)
        return
    actor_name = user.full_name.strip() or str(user.id)
    stamp = closed_stamp(sold, actor_name, res.closed_at)
    # До правок карточек: SQLite иначе держит запись на время сети.
    await session.commit()
    await NoticeUpdater(callback.bot).close(res.notices, stamp)
    await _stamp_pressed(callback.message, stamp)
    await callback.answer("Продано" if sold else "Отменил")
