from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from config import settings
from keyboards.callbacks import NavCB
from keyboards.menu import BTN_SERVICE, buyer_menu
from keyboards.service import manage_menu, service_menu

router = Router()


@router.message(F.text == BTN_SERVICE)
async def open_service(message: Message, state: FSMContext) -> None:
    user = message.from_user
    if user is None or not settings.is_admin(user.id):
        await message.answer("Нет доступа.", reply_markup=buyer_menu())
        return
    await state.clear()
    await message.answer("Сервис", reply_markup=service_menu())


@router.callback_query(NavCB.filter(F.to == "service"))
async def cb_service(callback: CallbackQuery) -> None:
    await callback.answer()
    if callback.message:
        await callback.message.edit_text("Сервис", reply_markup=service_menu())


@router.callback_query(NavCB.filter(F.to == "manage"))
async def cb_manage(callback: CallbackQuery) -> None:
    await callback.answer()
    if callback.message:
        await callback.message.edit_text(
            "Номенклатура: модели, цвета, флекс, загиб, хват и продавцы.",
            reply_markup=manage_menu(),
        )


@router.callback_query(F.data == "noop")
async def cb_noop(callback: CallbackQuery) -> None:
    await callback.answer()
