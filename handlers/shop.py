"""Меню покупателя и тема «Сообщение» канала. Каталог — в handlers.catalog."""

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import Message
from sqlalchemy import select

from config import settings
from db.shop_engine import shop_session_maker
from db.shop_models import DirectTopic
from keyboards.menu import SWITCH_TEXT, buyer_menu

router = Router()


@router.message(Command("shop"))
async def open_buyer_menu(message: Message, state: FSMContext) -> None:
    await state.clear()
    await message.answer(SWITCH_TEXT, reply_markup=buyer_menu())


@router.message(F.chat.is_direct_messages)
async def remember_direct_topic(message: Message) -> None:
    topic = message.direct_messages_topic
    if topic is None or topic.user is None or not settings.admin_chat:
        return
    try:
        full = await message.bot.get_chat(message.chat.id)
    except (TelegramBadRequest, TelegramForbiddenError):
        return
    parent = full.parent_chat
    channel_name = settings.admin_chat.lstrip("@").casefold()
    if parent is None or (parent.username or "").casefold() != channel_name:
        return
    async with shop_session_maker() as session:
        row = await session.scalar(
            select(DirectTopic).where(DirectTopic.telegram_id == topic.user.id)
        )
        if row is None:
            session.add(
                DirectTopic(
                    telegram_id=topic.user.id,
                    chat_id=message.chat.id,
                    topic_id=topic.topic_id,
                )
            )
        else:
            row.chat_id = message.chat.id
            row.topic_id = topic.topic_id
        await session.commit()
