"""Кабинет владельца: список админов, добавление и удаление."""

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message, MessageOriginUser, User
from sqlalchemy.ext.asyncio import AsyncSession

from config import settings
from db.shop_models import ShopAdmin
from keyboards.callbacks import OwnerCB
from keyboards.menu import BTN_CABINET
from keyboards.owner import admins_keyboard, cabinet_menu
from repositories.admins import AdminRepository
from states.owner import AddAdmin
from utils.access import IsOwner

router = Router()
_is_owner = IsOwner()
router.message.filter(_is_owner)
router.callback_query.filter(_is_owner)

_MAX_TELEGRAM_ID = 2**63 - 1
_ASK_ADMIN = "Пришли числовой ID или перешли сообщение будущего админа."


def _admin_label(admin: ShopAdmin) -> str:
    if admin.username:
        return f"{admin.name} (@{admin.username})"
    return f"{admin.name} · {admin.telegram_id}"


async def _admins_view(session: AsyncSession) -> tuple[str, InlineKeyboardMarkup]:
    admins = await AdminRepository(session).list()
    rows = [(admin.telegram_id, _admin_label(admin)) for admin in admins]
    text = "Админы" if rows else "Админов пока нет."
    return text, admins_keyboard(rows)


def _forwarded_user(message: Message) -> User | None:
    if message.forward_from is not None:
        return message.forward_from
    origin = message.forward_origin
    if isinstance(origin, MessageOriginUser):
        return origin.sender_user
    return None


def _person_from_message(message: Message) -> tuple[int, str, str | None] | None:
    forwarded = _forwarded_user(message)
    if forwarded is not None:
        name = forwarded.full_name.strip() or str(forwarded.id)
        return forwarded.id, name[:200], forwarded.username or None
    raw = (message.text or "").strip()
    if not raw.isdigit():
        return None
    telegram_id = int(raw)
    if telegram_id <= 0 or telegram_id > _MAX_TELEGRAM_ID:
        return None
    return telegram_id, str(telegram_id), None


async def _show_text(
    message: Message,
    text: str,
    markup: InlineKeyboardMarkup,
    *,
    edit: bool,
) -> None:
    if not edit:
        await message.answer(text, reply_markup=markup)
        return
    try:
        await message.edit_text(text, reply_markup=markup)
    except TelegramBadRequest as exc:
        if "message is not modified" in str(exc).lower():
            return
        await message.answer(text, reply_markup=markup)


@router.message(F.text == BTN_CABINET)
async def open_cabinet(message: Message, state: FSMContext) -> None:
    await state.clear()
    await message.answer("Кабинет", reply_markup=cabinet_menu())


@router.callback_query(OwnerCB.filter(F.action == "menu"))
async def back_to_cabinet(callback: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await callback.answer()
    message = callback.message
    if isinstance(message, Message):
        await _show_text(message, "Кабинет", cabinet_menu(), edit=True)


@router.callback_query(OwnerCB.filter(F.action == "admins"))
async def show_admins(
    callback: CallbackQuery,
    state: FSMContext,
    session: AsyncSession,
) -> None:
    await state.clear()
    await callback.answer()
    message = callback.message
    if not isinstance(message, Message):
        return
    text, markup = await _admins_view(session)
    await _show_text(message, text, markup, edit=True)


@router.callback_query(OwnerCB.filter(F.action == "adm_add"))
async def ask_new_admin(callback: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(AddAdmin.waiting)
    message = callback.message
    if isinstance(message, Message):
        await callback.answer()
        await message.answer(_ASK_ADMIN)
        return
    await callback.answer(_ASK_ADMIN, show_alert=True)


@router.message(AddAdmin.waiting)
async def save_new_admin(
    message: Message,
    state: FSMContext,
    session: AsyncSession,
) -> None:
    actor = message.from_user
    if actor is None:
        return
    if _forwarded_user(message) is None and message.forward_origin is not None:
        await message.answer("Автор пересланного сообщения скрыт. Пришли числовой ID.")
        return
    person = _person_from_message(message)
    if person is None:
        await message.answer("Нужен числовой ID или пересланное сообщение.")
        return
    telegram_id, name, username = person
    if settings.is_owner(telegram_id):
        await message.answer("Это ID владельца. Пришли ID другого человека.")
        return
    already = await AdminRepository(session).add(telegram_id, name, username, actor.id)
    await state.clear()
    text, markup = await _admins_view(session)
    status = "Этот ID уже в списке админов." if already else "Админ добавлен."
    await message.answer(f"{status}\n\n{text}", reply_markup=markup)


@router.callback_query(OwnerCB.filter(F.action.in_({"adm_del", "del_admin"})))
async def delete_admin(
    callback: CallbackQuery,
    callback_data: OwnerCB,
    state: FSMContext,
    session: AsyncSession,
) -> None:
    telegram_id = callback_data.item_id
    if settings.is_owner(telegram_id):
        await callback.answer("Владельца удалить нельзя.", show_alert=True)
        return
    await state.clear()
    removed = await AdminRepository(session).remove(telegram_id)
    await callback.answer("Удалил" if removed else "Этого админа уже нет")
    message = callback.message
    if not isinstance(message, Message):
        return
    text, markup = await _admins_view(session)
    await _show_text(message, text, markup, edit=True)
