from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message
from sqlalchemy.ext.asyncio import AsyncSession

from keyboards.callbacks import NavCB
from keyboards.menu import BTN_SERVICE, buyer_menu
from keyboards.service import service_menu
from utils.access import Role, RoleResolver

router = Router()


async def _staff(session: AsyncSession, user_id: int | None) -> bool:
    """«Сервис» и возврат в меню персонала: владелец или админ из таблицы."""
    if user_id is None:
        return False
    role = await RoleResolver.role_of(session, user_id)
    return role in {Role.OWNER, Role.ADMIN}


@router.message(F.text == BTN_SERVICE)
async def open_service(message: Message, state: FSMContext, session: AsyncSession) -> None:
    user = message.from_user
    if not await _staff(session, user.id if user else None):
        await message.answer("Нет доступа.", reply_markup=buyer_menu())
        return
    await state.clear()
    await message.answer("Сервис", reply_markup=service_menu())


@router.callback_query(NavCB.filter(F.to == "service"))
async def cb_service(callback: CallbackQuery, session: AsyncSession) -> None:
    user = callback.from_user
    if not await _staff(session, user.id if user else None):
        await callback.answer("Нет доступа", show_alert=True)
        return
    await callback.answer()
    if callback.message:
        await callback.message.edit_text("Сервис", reply_markup=service_menu())


@router.callback_query(F.data == "noop")
async def cb_noop(callback: CallbackQuery) -> None:
    await callback.answer()
