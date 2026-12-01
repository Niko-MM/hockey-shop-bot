from aiogram import Router
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.types import Message

from config import settings
from keyboards.menu import SWITCH_TEXT, buyer_menu, main_menu

router = Router()


def _is_admin(message: Message) -> bool:
    user = message.from_user
    return user is not None and settings.is_admin(user.id)


@router.message(CommandStart())
async def cmd_start(message: Message) -> None:
    if _is_admin(message):
        await message.answer(SWITCH_TEXT, reply_markup=main_menu())
        return
    await message.answer(SWITCH_TEXT, reply_markup=buyer_menu())


@router.message(Command("cancel"))
async def cmd_cancel(message: Message, state: FSMContext) -> None:
    await state.clear()
    if _is_admin(message):
        await message.answer("Отменил.", reply_markup=main_menu())
        return
    await message.answer("Отменил.", reply_markup=buyer_menu())


@router.message(Command("admin"))
async def cmd_admin(message: Message, state: FSMContext) -> None:
    await state.clear()
    if not _is_admin(message):
        await message.answer("Нет доступа.", reply_markup=buyer_menu())
        return
    await message.answer(SWITCH_TEXT, reply_markup=main_menu())
