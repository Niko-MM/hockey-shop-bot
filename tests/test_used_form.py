"""Форма б/у клюшки: описание, фото, предпросмотр, сохранение и отмена.

Хендлеры — обычные async-функции: декоратор aiogram 3 возвращает их же, роутер не нужен.
"""

from unittest.mock import AsyncMock, MagicMock

import pytest
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

import handlers.used
from config import settings
from db.shop_models import UsedPhoto, UsedStick
from states.used import UsedStickForm

pytestmark = pytest.mark.asyncio

_STENCIL = (
    "Фирма:\n"
    "Загиб:\n"
    "Флекс:\n"
    "Длина:\n"
    "Город:\n"
    "Цена: 3 000₽\n"
    "Зона ремонта:"
)


def _bind(monkeypatch, shop_session) -> tuple[FSMContext, MagicMock, MagicMock]:
    """Память FSM и фейки сообщения. Запись идёт в ту же базу, что и фикстура shop_session."""
    monkeypatch.setattr(
        handlers.used,
        "shop_session_maker",
        async_sessionmaker(shop_session.bind, expire_on_commit=False),
    )
    monkeypatch.setattr(handlers.used, "_ALBUM_WAIT", 0)
    monkeypatch.setattr(settings, "owner_ids", [10])

    state = FSMContext(
        storage=MemoryStorage(),
        key=StorageKey(bot_id=1, chat_id=10, user_id=10),
    )
    message = MagicMock()
    message.answer = AsyncMock(return_value=MagicMock(message_id=11))
    message.answer_photo = AsyncMock(return_value=MagicMock(message_id=12))
    message.edit_caption = AsyncMock()
    message.edit_text = AsyncMock()
    message.edit_reply_markup = AsyncMock()
    message.photo = [MagicMock(file_id="f1")]
    message.media_group_id = None
    message.caption = None
    message.text = None
    message.bot.edit_message_reply_markup = AsyncMock()
    message.chat.id = 10

    callback = MagicMock()
    callback.answer = AsyncMock()
    callback.message = message
    callback.from_user = MagicMock(id=10)
    return state, message, callback


async def _to_preview(state: FSMContext, message: MagicMock, callback: MagicMock) -> None:
    """Состояние description, трафарет с ценой 3 000₽ и два снимка — до предпросмотра."""
    await state.set_state(UsedStickForm.description)
    await state.update_data(kind="player", grip="left")
    message.text = _STENCIL
    await handlers.used.take_description(message, state)
    for file_id in ("f1", "f2"):
        message.photo = [MagicMock(file_id=file_id)]
        message.media_group_id = None
        await handlers.used.take_photo(message, state)
    await handlers.used.preview_used(callback, state)


async def _sticks(shop_session) -> list[UsedStick]:
    return list(await shop_session.scalars(select(UsedStick).order_by(UsedStick.id)))


async def _file_ids(shop_session, stick_id: int) -> list[str]:
    photos = await shop_session.scalars(
        select(UsedPhoto).where(UsedPhoto.stick_id == stick_id).order_by(UsedPhoto.position)
    )
    return [photo.file_id for photo in photos]


async def test_full_path_saves_one_stick_with_price_and_photos(shop_session, monkeypatch):
    state, message, callback = _bind(monkeypatch, shop_session)
    await _to_preview(state, message, callback)
    await handlers.used.save_used(callback, state)

    sticks = await _sticks(shop_session)
    assert len(sticks) == 1
    stick = sticks[0]
    assert stick.created_by == 10
    assert stick.price == 3000
    assert await _file_ids(shop_session, stick.id) == ["f1", "f2"]

    text = message.answer.await_args_list[-1].args[0]
    assert "добавлена в карусель" in text
    assert "Фото: 2 шт." in text
    assert "3 000 ₽" in text


async def test_edit_text_keeps_photos_and_returns_to_preview(shop_session, monkeypatch):
    state, message, callback = _bind(monkeypatch, shop_session)
    await _to_preview(state, message, callback)
    photos_before = list((await state.get_data())["photos"])

    await handlers.used.used_edit_text(callback, state)
    message.text = "Фирма: CCM\nЦена: 1000"
    await handlers.used.take_description(message, state)

    data = await state.get_data()
    assert data["description"] == "Фирма: CCM\nЦена: 1000"
    assert data["photos"] == photos_before == ["f1", "f2"]
    assert await state.get_state() == UsedStickForm.preview


async def test_add_photo_appends_before_preview(shop_session, monkeypatch):
    state, message, callback = _bind(monkeypatch, shop_session)
    await _to_preview(state, message, callback)

    await handlers.used.used_add_photos(callback, state)
    message.photo = [MagicMock(file_id="f3")]
    message.media_group_id = None
    await handlers.used.take_photo(message, state)
    await handlers.used.preview_used(callback, state)

    assert (await state.get_data())["photos"] == ["f1", "f2", "f3"]


async def test_eleventh_photo_stops_at_album_limit(shop_session, monkeypatch):
    state, message, _callback = _bind(monkeypatch, shop_session)
    full = [f"f{index}" for index in range(1, 11)]
    await state.set_state(UsedStickForm.photos)
    await state.update_data(photos=full)
    message.photo = [MagicMock(file_id="f11")]
    message.media_group_id = None

    await handlers.used.take_photo(message, state)

    assert (await state.get_data())["photos"] == full
    assert "максимум" in message.answer.await_args.args[0]


async def test_second_save_does_not_insert_another_stick(shop_session, monkeypatch):
    state, message, callback = _bind(monkeypatch, shop_session)
    await _to_preview(state, message, callback)

    await handlers.used.save_used(callback, state)
    await handlers.used.save_used(callback, state)

    assert len(await _sticks(shop_session)) == 1


async def test_cancel_clears_state_and_writes_nothing(shop_session, monkeypatch):
    state, message, callback = _bind(monkeypatch, shop_session)
    await _to_preview(state, message, callback)

    await handlers.used.cancel_used(callback, state)

    assert await state.get_state() is None
    assert await state.get_data() == {}
    assert await _sticks(shop_session) == []
