"""Экран «Заявки»: каталог и б/у в одном списке для владельца и админа."""

from datetime import datetime, timezone
from decimal import Decimal

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder
from sqlalchemy.ext.asyncio import AsyncSession

from db.shop_models import ReservationNotice, ReservationStatus, ShopReservation
from keyboards.callbacks import ShopCB
from keyboards.menu import BTN_ORDERS
from keyboards.shop import reservation_admin_keyboard
from repositories.orders import OrderView, OrdersRepository
from utils.access import IsStaff
from utils.money import format_money

router = Router()
_is_staff = IsStaff()
router.message.filter(_is_staff)
router.callback_query.filter(_is_staff)

_ORDERS_LIMIT = 50
_BUTTON_LIMIT = 64
_CAPTION_LIMIT = 1024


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
    kind = "Б/у" if view.kind == "used" else "Каталог"
    suffix = f" · {_age(view.created_at)}"
    head = " ".join(f"{kind} · {view.title}".split())
    label = f"{head}{suffix}"
    if len(label) <= _BUTTON_LIMIT:
        return label
    room = _BUTTON_LIMIT - len(suffix) - 1
    if room < 1:
        return label[:_BUTTON_LIMIT]
    return f"{head[:room].rstrip()}…{suffix}"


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


def _card_text(reservation: ShopReservation, view: OrderView | None) -> str:
    created_at = view.created_at if view is not None else reservation.created_at
    lines = [f"Бронь каталога · ждёт {_age(created_at)}", ""]
    if view is not None:
        lines.extend([f"Покупатель: {view.customer_label}", "", view.title, ""])
        amount = view.amount
    else:
        amount = Decimal(reservation.unit_price) * reservation.quantity
    lines.append(f"Количество: {reservation.quantity}")
    lines.append(f"Сумма: {format_money(amount)}")
    return "\n".join(lines)


def _closed_text(sold: bool, *, receipt: bool) -> str:
    mark = "Продано" if sold else "Отмена"
    if receipt:
        return f"Чек\n\n{mark}"
    return f"Бронь закрыта.\n\n{mark}"


def _photo_instead_of_text(exc: TelegramBadRequest) -> bool:
    return "no text in the message" in str(exc).lower()


async def _edit_notice(bot: Bot, notice: ReservationNotice, text: str) -> None:
    """Правит текст или подпись фото. Чужое сообщение пропускает."""
    target = {"chat_id": notice.chat_id, "message_id": notice.message_id}
    markup = {"reply_markup": None} if notice.with_buttons else {}
    try:
        await bot.edit_message_text(text, **target, **markup)
        return
    except TelegramForbiddenError:
        return
    except TelegramBadRequest as exc:
        if not _photo_instead_of_text(exc):
            return
    try:
        await bot.edit_message_caption(caption=text[:_CAPTION_LIMIT], **target, **markup)
    except (TelegramBadRequest, TelegramForbiddenError):
        return


async def _show_text(
    message: Message,
    text: str,
    markup: InlineKeyboardMarkup | None,
) -> None:
    try:
        await message.edit_text(text, reply_markup=markup)
    except TelegramBadRequest as exc:
        if "message is not modified" in str(exc).lower():
            return
        await message.answer(text, reply_markup=markup)


async def _mark_pressed(
    callback: CallbackQuery,
    text: str,
    seen: set[tuple[int, int]],
) -> None:
    """Карточка из списка не лежит в ReservationNotice — её закрываем отдельно."""
    message = callback.message
    if not isinstance(message, Message):
        return
    key = (message.chat.id, message.message_id)
    if key in seen:
        return
    try:
        if message.photo:
            await message.edit_caption(caption=text[:_CAPTION_LIMIT], reply_markup=None)
        else:
            await message.edit_text(text, reply_markup=None)
    except (TelegramBadRequest, TelegramForbiddenError):
        return


@router.message(F.text == BTN_ORDERS)
async def open_orders(message: Message, state: FSMContext, session: AsyncSession) -> None:
    await state.clear()
    text, markup = await _orders_screen(session)
    await message.answer(text, reply_markup=markup)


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
    card = _card_text(reservation, view)
    markup = reservation_admin_keyboard(reservation.id)
    if isinstance(message, Message):
        await _show_text(message, card, markup)
        return
    if callback.from_user is not None:
        await callback.bot.send_message(callback.from_user.id, card, reply_markup=markup)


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
    result = await OrdersRepository(session).close_reservation(
        callback_data.item_id,
        sold=sold,
        closed_by=user.id,
    )
    if result.already_closed:
        await callback.answer("Бронь уже закрыта", show_alert=True)
        return
    seen: set[tuple[int, int]] = set()
    for notice in result.notices:
        key = (notice.chat_id, notice.message_id)
        if key in seen:
            continue
        seen.add(key)
        await _edit_notice(
            callback.bot,
            notice,
            _closed_text(sold, receipt=not notice.with_buttons),
        )
    await _mark_pressed(callback, _closed_text(sold, receipt=False), seen)
    await callback.answer("Продано" if sold else "Отменил")
