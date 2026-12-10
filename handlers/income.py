# pyright: reportUnusedCallResult=false
from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from config import settings
from keyboards.callbacks import IncomeCB
from keyboards.menu import BTN_INCOME, buyer_menu
from utils.access import admin_only

router = admin_only(Router())


def _income_menu() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="Подержанная клюшка",
                    callback_data=IncomeCB(action="gate", step="used").pack(),
                )
            ]
        ]
    )


@router.message(F.text == BTN_INCOME)
async def open_income(message: Message, state: FSMContext) -> None:
    user = message.from_user
    if user is None or not settings.is_admin(user.id):
        await message.answer("Нет доступа.", reply_markup=buyer_menu())
        return
    await state.clear()
    await message.answer("Поступление", reply_markup=_income_menu())


@router.callback_query(IncomeCB.filter(F.action == "gate"))
async def income_gate(
    callback: CallbackQuery,
    callback_data: IncomeCB,
    state: FSMContext,
) -> None:
    message = callback.message
    if not isinstance(message, Message) or callback_data.step != "used":
        await callback.answer()
        return
    await callback.answer()
    from handlers.used import begin_used

    await begin_used(message, state)
