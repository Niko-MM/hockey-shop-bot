"""Списание по номеру: б/у, заявка каталога или одна штука партии."""

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message
from sqlalchemy.ext.asyncio import AsyncSession

from keyboards.callbacks import ShopCB
from keyboards.menu import (
    BTN_ACCESSORIES,
    BTN_GEAR,
    BTN_INCOME,
    BTN_ORDERS,
    BTN_REPAIRED,
    BTN_SERVICE,
    BTN_STICKS,
    BTN_USED_JOURNAL,
)
from keyboards.service import service_menu, writeoff_confirm_keyboard
from repositories.writeoff import WriteoffRepository, WriteoffTarget, parse_number
from services.order_code import order_code
from services.order_notices import NoticeUpdater, closed_stamp
from states.used import UsedWriteoff
from utils.access import IsStaff
from utils.money import format_money

router = Router()
_is_staff = IsStaff()
router.message.filter(_is_staff)
router.callback_query.filter(_is_staff)

_MENU_TEXTS = frozenset({BTN_STICKS, BTN_GEAR, BTN_ACCESSORIES, BTN_REPAIRED})
_STAFF_BUTTONS = frozenset({BTN_INCOME, BTN_SERVICE, BTN_USED_JOURNAL, BTN_ORDERS})

_KIND_LABEL = {"used": "Б/у", "order": "Заявка", "batch": "Партия"}
_PROMPT = "Номер товара или заявки, например #0012."
_NOT_FOUND = "Не нашёл {code}. Проданное и списанное не показываю."
_ALREADY = "Уже списано или закрыто"
_MARK = "✅ Списано"
_CAPTION_LIMIT = 1024
_WRITEOFF_ACTIONS = frozenset({"wo_used", "wo_order", "wo_batch"})


def _card_text(target: WriteoffTarget) -> str:
    kind = _KIND_LABEL.get(target.kind, target.kind)
    lines = [f"{kind} · {order_code(target.key)}", "", target.title]
    if target.lines:
        lines.append("")
        lines.extend(target.lines)
    lines.append("")
    money = format_money(target.price)
    if target.kind == "order":
        lines.append(f"Сумма: {money}")
    else:
        lines.append(f"Цена: {money}")
    if target.kind == "batch":
        lines.append(f"Спишется 1 шт из {target.quantity}")
    return "\n".join(lines)


def _fit_caption(text: str) -> str:
    if len(text) <= _CAPTION_LIMIT:
        return text
    return text[: _CAPTION_LIMIT - 1].rstrip() + "…"


def _with_mark(current: str, *, caption: bool) -> str:
    mark = f"\n\n{_MARK}"
    text = f"{current}{mark}" if current else _MARK
    if not caption or len(text) <= _CAPTION_LIMIT:
        return text
    room = _CAPTION_LIMIT - len(mark)
    if room < 1:
        return _MARK[:_CAPTION_LIMIT]
    head = current[:room].rstrip()
    return f"{head}{mark}" if head else _MARK[:_CAPTION_LIMIT]


async def _mark_written_off(message: Message | None) -> None:
    """Дописывает «✅ Списано» и снимает кнопки. Повтор той же правки — не ошибка."""
    if not isinstance(message, Message):
        return
    photo = bool(message.photo)
    current = (message.caption if photo else message.text) or ""
    text = _with_mark(current, caption=photo)
    try:
        if photo:
            await message.edit_caption(caption=text, reply_markup=None)
        else:
            await message.edit_text(text, reply_markup=None)
    except TelegramBadRequest:
        return


@router.callback_query(ShopCB.filter(F.action == "woff"))
async def ask_writeoff(callback: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(UsedWriteoff.number)
    await callback.answer()
    message = callback.message
    if isinstance(message, Message):
        try:
            await message.edit_text(_PROMPT)
            return
        except TelegramBadRequest:
            await message.answer(_PROMPT)
            return
    if callback.from_user is not None:
        await callback.bot.send_message(callback.from_user.id, _PROMPT)


@router.message(
    UsedWriteoff.number,
    F.text,
    ~F.text.in_(_STAFF_BUTTONS),
    ~F.text.in_(_MENU_TEXTS),
    ~F.text.startswith("/"),
)
async def enter_writeoff_number(
    message: Message,
    state: FSMContext,
    session: AsyncSession,
) -> None:
    raw = (message.text or "").strip()
    number = parse_number(raw)
    target = await WriteoffRepository(session).find(number) if number is not None else None
    if target is None:
        code = order_code(number) if number is not None else raw
        await message.answer(_NOT_FOUND.format(code=code or "этот номер"))
        return
    await state.clear()
    text = _card_text(target)
    markup = writeoff_confirm_keyboard(target.kind, target.key)
    if target.photo_file_id:
        try:
            await message.answer_photo(
                target.photo_file_id,
                caption=_fit_caption(text),
                reply_markup=markup,
            )
        except TelegramBadRequest:
            await message.answer(text, reply_markup=markup)
        return
    await message.answer(text, reply_markup=markup)


@router.callback_query(ShopCB.filter(F.action.in_(_WRITEOFF_ACTIONS)))
async def confirm_writeoff(
    callback: CallbackQuery,
    callback_data: ShopCB,
    session: AsyncSession,
) -> None:
    """Вид с кнопки ищем заново: свободная б/у могла уйти в бронь."""
    user = callback.from_user
    if user is None:
        await callback.answer(_ALREADY, show_alert=True)
        return
    repo = WriteoffRepository(session)
    kind = callback_data.action.removeprefix("wo_")
    target = await repo.find_exact(kind, callback_data.item_id)
    if target is None:
        await callback.answer(_ALREADY, show_alert=True)
        return
    result = await repo.apply(target.kind, target.key, user.id)
    if not result.done:
        await callback.answer(_ALREADY, show_alert=True)
        return
    # До правок карточек: SQLite иначе держит запись на время сети.
    await session.commit()
    if result.closed_at is not None:
        await NoticeUpdater(callback.bot).close(
            result.notices,
            closed_stamp(True, user.full_name, result.closed_at),
        )
    await _mark_written_off(callback.message if isinstance(callback.message, Message) else None)
    await callback.answer()


@router.callback_query(ShopCB.filter(F.action == "wo_no"))
async def cancel_writeoff(callback: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await callback.answer()
    message = callback.message
    if not isinstance(message, Message):
        if callback.from_user is not None:
            await callback.bot.send_message(
                callback.from_user.id,
                "Не списал.",
                reply_markup=service_menu(),
            )
        return
    try:
        if message.photo:
            await message.edit_caption(caption="Не списал.", reply_markup=None)
            await message.answer("Сервис", reply_markup=service_menu())
            return
        await message.edit_text("Не списал.", reply_markup=service_menu())
    except TelegramBadRequest:
        await message.answer("Не списал.", reply_markup=service_menu())
