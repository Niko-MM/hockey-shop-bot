from aiogram import Router
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.types import Message
from sqlalchemy.ext.asyncio import AsyncSession

from config import settings
from keyboards.menu import SWITCH_TEXT, menu_for
from repositories.admins import AdminRepository
from repositories.stats import touch_user
from utils.access import Role, RoleResolver

router = Router()

_WELCOME = (
    "🏒 <b>Добрый день! Вас приветствует магазин «ХОККЕЮГА».</b>\n\n"
    "В нашем каталоге Вы можете подобрать клюшки и хоккейную экипировку.\n\n"
    "👇 <b>Выберите категорию товаров, которая Вас интересует:</b>"
)


async def _role(message: Message, session: AsyncSession) -> Role:
    user = message.from_user
    if user is None:
        return Role.BUYER
    return await RoleResolver.role_of(session, user.id)


@router.message(CommandStart())
async def cmd_start(message: Message, session: AsyncSession) -> None:
    if message.from_user is not None:
        await touch_user(session, message.from_user)
    role = await _role(message, session)
    if role is Role.OWNER:
        await AdminRepository(session).bootstrap(settings.admin_ids)
    if role is Role.BUYER:
        await message.answer(_WELCOME, reply_markup=menu_for(role), parse_mode="HTML")
        return
    await message.answer(SWITCH_TEXT, reply_markup=menu_for(role))


@router.message(Command("cancel"))
async def cmd_cancel(message: Message, state: FSMContext, session: AsyncSession) -> None:
    await state.clear()
    role = await _role(message, session)
    await message.answer("Отменил.", reply_markup=menu_for(role))


@router.message(Command("boss"))
async def cmd_boss(message: Message, state: FSMContext, session: AsyncSession) -> None:
    role = await _role(message, session)
    if role is not Role.OWNER:
        await message.answer("Нет доступа.")
        return
    await state.clear()
    await message.answer(SWITCH_TEXT, reply_markup=menu_for(role))


@router.message(Command("admin"))
async def cmd_admin(message: Message, state: FSMContext, session: AsyncSession) -> None:
    await state.clear()
    role = await _role(message, session)
    if role is Role.BUYER:
        await message.answer("Нет доступа.", reply_markup=menu_for(role))
        return
    await message.answer(SWITCH_TEXT, reply_markup=menu_for(role))
