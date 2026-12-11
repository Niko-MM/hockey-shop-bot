"""Экран «Заявки»: каталог и б/у в одном списке для владельца и админа."""

from datetime import datetime, timezone
from decimal import Decimal

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder
from sqlalchemy.ext.asyncio import AsyncSession

from db.shop_models import ReservationStatus, ShopReservation
from keyboards.callbacks import ShopCB
from keyboards.menu import BTN_ORDERS
from keyboards.shop import reservation_admin_keyboard
from repositories.orders import OrderView, OrdersRepository
from services.order_code import order_code
from services.order_notices import NoticeUpdater, closed_stamp
from utils.access import IsStaff
from utils.money import format_money

router = Router()
_is_staff = IsStaff()
router.message.filter(_is_staff)
router.callback_query.filter(_is_staff)

_ORDERS_LIMIT = 50
_BUTTON_LIMIT = 64


def _age(created_at: datetime) -> str:
    if created_at.tzinfo is None:
        created_at = created_at.replace(tzinfo=timezone.utc)
    minutes = max(0, int((datetime.now(timezone.utc) - created_at).total_seconds() // 60))
    if minutes < 60:
        return f"{minutes} мин"
    if minutes < 60 * 24:
        return f"{minutes // 60} ч"
    return f"{minutes // (60 * 24)} д"


def _button_text(view: OrderView) -> str:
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


def _open_callback(view: OrderView) -> str:
    action = "uo_open" if view.kind == "used" else "rsv_open"
    return ShopCB(action=action, item_id=view.order_id).pack()


async def _orders_screen(session: AsyncSession) -> tuple[str, InlineKeyboardMarkup | None]:
    views = await OrdersRepository(session).waiting()
    if not views:
        return "Заявок нет.", None
    builder = InlineKeyboardBuilder()
    for view in views[:_ORDERS_LIMIT]:
        builder.button(text=_button_text(view), callback_data=_open_callback(view))
    builder.adjust(1)
    text = f"Заявок: {len(views)}"
    if len(views) > _ORDERS_LIMIT:
        text = f"{text}. Показаны первые {_ORDERS_LIMIT}, старые сверху."
    else:
        text = f"{text}. Старые сверху."
    return text, builder.as_markup()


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
        amount = view.amount
    else:
        amount = Decimal(reservation.unit_price) * reservation.quantity
    lines.append(f"Количество: {reservation.quantity}")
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


@router.message(F.text == BTN_ORDERS)
async def open_orders(message: Message, state: FSMContext, session: AsyncSession) -> None:
    await state.clear()
    text, markup = await _orders_screen(session)
    await message.answer(text, reply_markup=markup)


@router.callback_query(ShopCB.filter(F.action == "orders"))
async def show_orders(callback: CallbackQuery, session: AsyncSession) -> None:
    """«« Заявки» с карточки. Фото удаляется, список приходит новым сообщением."""
    text, markup = await _orders_screen(session)
    await callback.answer()
    message = callback.message
    if isinstance(message, Message):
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
    await NoticeUpdater(callback.bot).close(res.notices, stamp)
    await _stamp_pressed(callback.message, stamp)
    await callback.answer("Продано" if sold else "Отменил")
