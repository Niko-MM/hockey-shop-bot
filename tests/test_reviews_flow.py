"""Карусель, форма и модерация отзывов. Telegram не вызывается: сессия бота запоминает методы.

Список «Заявки» у персонала идёт через роутер заявок в том же диспетчере.
Колода б/у подключена сразу после отзывов, как в bot.py: иначе «‹» и «›» глотает она.
"""

import contextvars
import logging
from datetime import datetime, timezone
from decimal import Decimal

import pytest
import pytest_asyncio
from aiogram import BaseMiddleware, Bot, Dispatcher
from aiogram.client.session.base import BaseSession
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.fsm.context import FSMContext
from aiogram.methods import (
    AnswerCallbackQuery,
    DeleteMessage,
    DeleteMessages,
    EditMessageCaption,
    EditMessageMedia,
    EditMessageReplyMarkup,
    EditMessageText,
    SendMediaGroup,
    SendMessage,
    SendPhoto,
)
from aiogram.types import (
    CallbackQuery,
    Chat,
    InputMediaPhoto,
    Message,
    PhotoSize,
    Update,
    User,
)
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from config import settings
from db.shop_models import Review, UsedOrder, UsedOrderStatus, UsedStick, UsedStickStatus
from handlers.orders import _REVIEW_ALBUMS, router as orders_router
from handlers.reviews import (
    ReviewBrowse,
    ReviewForm,
    _NOTICES,
    moderation_notices,
    router as reviews_router,
)
from handlers.used import router as used_router
from keyboards.callbacks import ShopCB
from keyboards.menu import (
    BTN_DECK_EXIT,
    BTN_DECK_NEXT,
    BTN_DECK_PREV,
    BTN_ORDERS,
    BTN_REVIEWS,
    SWITCH_TEXT,
    buyer_menu,
)
from keyboards.reviews import (
    BTN_WRITE_REVIEW,
    ReviewCB,
    format_moderation_review,
    format_public_review,
    review_moderation_kb,
    review_photos_step_kb,
    reviews_reply_kb,
)
from keyboards.shop import orders_list_keyboard
from repositories.admins import AdminRepository
from repositories.orders import OrdersRepository
from repositories.reviews import ReviewRepository

pytestmark = pytest.mark.asyncio

BUYER_ID = 501
OWNER_ID = 91001
ADMIN_ID = 91002
_TOKEN = "100000001:reviews-flow-test"
_WHEN = datetime(2026, 12, 12, 8, 0, tzinfo=timezone.utc)
_STAMP_AT = datetime(2026, 12, 11, 11, 5, tzinfo=timezone.utc)
_EMPTY = "Опубликованных отзывов пока нет."
_THANKS = "Спасибо! Отзыв отправлен на проверку."
_PENDING = "У тебя уже есть отзыв на модерации."
_ALREADY = "Отзыв уже обработан"
_PUBLISHED = "Отзыв опубликован"
_DECLINED = "Отзыв отклонён"
_ORDERS_BACK = "« Заявки"
_ALBUM_BUTTONS = "Опубликовать или отклонить."
_REVIEW_OLD = datetime(2026, 12, 11, 8, 5, tzinfo=timezone.utc)
_REVIEW_NEW = datetime(2026, 12, 11, 9, 5, tzinfo=timezone.utc)
_ORDER_AT = datetime(2026, 12, 11, 10, 5, tzinfo=timezone.utc)
_HIDDEN_AT = datetime(2026, 12, 11, 7, 5, tzinfo=timezone.utc)
OLDEST = datetime(2026, 1, 1, 9, 0, tzinfo=timezone.utc)
MIDDLE = datetime(2026, 6, 1, 9, 0, tzinfo=timezone.utc)
NEWEST = datetime(2026, 9, 1, 9, 0, tzinfo=timezone.utc)

_SESSION: contextvars.ContextVar[AsyncSession] = contextvars.ContextVar("reviews_flow_session")


class _FrozenDateTime(datetime):
    """11:05 UTC. В Europe/Moscow это 14:05, как в штампе заявки."""

    @classmethod
    def now(cls, tz=None):
        if tz is None:
            return _STAMP_AT.replace(tzinfo=None)
        return _STAMP_AT.astimezone(tz)


class _SessionMiddleware(BaseMiddleware):
    async def __call__(self, handler, event, data):
        data["session"] = _SESSION.get()
        return await handler(event, data)


_DP = Dispatcher()
_DP.update.middleware(_SessionMiddleware())
# Как в bot.py: отзывы раньше колоды б/у, иначе та забирает «‹», «›» и «Выйти».
_DP.include_router(reviews_router)
_DP.include_router(used_router)
_DP.include_router(orders_router)


class _Api(BaseSession):
    """Принимает методы aiogram и отвечает сообщениями с растущим message_id.

    Повтор той же подписи, когда кнопки уже сняты, — «message is not modified»,
    как отвечает Telegram после NoticeUpdater.
    """

    def __init__(self) -> None:
        super().__init__()
        self.calls: list[object] = []
        self.delivered: list[tuple[object, int]] = []
        self.ignored: list[object] = []
        self.failed: list[object] = []
        self.blocked: list[SendMessage] = []
        self.media_groups: list[tuple[SendMediaGroup, list[int]]] = []
        self.forbidden: set[int] = set()
        self.missing: set[int] = set()
        self.fail_edits = False
        self.fail_answer = False
        self.cards: dict[tuple[int, int], dict[str, object]] = {}
        self._seq = 100

    async def close(self) -> None:
        return None

    async def stream_content(self, url, headers=None, timeout=30, chunk_size=65536, raise_for_status=True):
        if False:
            yield b""

    def _next_id(self) -> int:
        self._seq += 1
        return self._seq

    def _key(self, method) -> tuple[int, int]:
        return (int(method.chat_id), int(method.message_id))

    def _outgoing(
        self,
        chat_id: int,
        *,
        text: str | None = None,
        caption: str | None = None,
        photo: str | None = None,
    ) -> Message:
        message_id = self._next_id()
        sizes = None
        if photo is not None:
            sizes = [
                PhotoSize(
                    file_id=photo,
                    file_unique_id=f"out{message_id}",
                    width=8,
                    height=8,
                )
            ]
        return Message(
            message_id=message_id,
            date=_WHEN,
            chat=Chat(id=int(chat_id), type="private"),
            text=text,
            caption=caption,
            photo=sizes,
        )

    def _remember(self, chat_id: int, message_id: int, **fields) -> None:
        state = self.cards.setdefault((int(chat_id), int(message_id)), {})
        state.update(fields)

    def _unchanged(self, method) -> bool:
        state = self.cards.get(self._key(method))
        if not state or state.get("markup") is not None or method.reply_markup is not None:
            return False
        if isinstance(method, EditMessageCaption):
            return state.get("caption") == method.caption
        return state.get("text") == method.text

    async def make_request(self, bot, method, timeout=None):
        if isinstance(method, AnswerCallbackQuery) and self.fail_answer:
            raise TelegramBadRequest(
                method=method,
                message="Bad Request: query is too old",
            )
        if isinstance(method, SendMessage) and method.chat_id in self.forbidden:
            self.blocked.append(method)
            raise TelegramForbiddenError(
                method=method,
                message="Forbidden: bot was blocked by the user",
            )
        if (
            isinstance(method, (SendMessage, SendPhoto, SendMediaGroup))
            and int(method.chat_id) in self.missing
        ):
            raise TelegramBadRequest(
                method=method,
                message="Bad Request: chat not found",
            )
        if self.fail_edits and isinstance(method, (EditMessageText, EditMessageCaption)):
            self.failed.append(method)
            raise TelegramBadRequest(
                method=method,
                message="Bad Request: message to edit not found",
            )
        if isinstance(method, (EditMessageText, EditMessageCaption)) and self._unchanged(method):
            self.ignored.append(method)
            raise TelegramBadRequest(
                method=method,
                message="Bad Request: message is not modified",
            )

        self.calls.append(method)
        if isinstance(method, SendMessage):
            message = self._outgoing(method.chat_id, text=method.text)
            self._remember(
                method.chat_id,
                message.message_id,
                text=method.text,
                caption=None,
                markup=method.reply_markup,
            )
            self.delivered.append((method, message.message_id))
            return message
        if isinstance(method, SendPhoto):
            photo = method.photo if isinstance(method.photo, str) else "photo"
            message = self._outgoing(method.chat_id, caption=method.caption, photo=photo)
            self._remember(
                method.chat_id,
                message.message_id,
                text=None,
                caption=method.caption,
                markup=method.reply_markup,
            )
            self.delivered.append((method, message.message_id))
            return message
        if isinstance(method, SendMediaGroup):
            messages = []
            for item in method.media:
                photo = item.media if isinstance(item.media, str) else "photo"
                messages.append(
                    self._outgoing(method.chat_id, caption=item.caption, photo=photo)
                )
            self.media_groups.append((method, [item.message_id for item in messages]))
            return messages
        if isinstance(method, EditMessageCaption):
            self._remember(method.chat_id, method.message_id, caption=method.caption, markup=method.reply_markup)
            return True
        if isinstance(method, EditMessageText):
            self._remember(method.chat_id, method.message_id, text=method.text, markup=method.reply_markup)
            return True
        if isinstance(method, EditMessageMedia):
            caption = method.media.caption if isinstance(method.media, InputMediaPhoto) else None
            self._remember(method.chat_id, method.message_id, caption=caption, markup=method.reply_markup)
            return True
        if isinstance(method, (EditMessageReplyMarkup, DeleteMessage, DeleteMessages, AnswerCallbackQuery)):
            return True
        raise AssertionError(type(method).__name__)


class _Flow:
    def __init__(self, bot: Bot, api: _Api, session: AsyncSession) -> None:
        self.bot = bot
        self.api = api
        self.session = session
        self._n = 0

    def _next(self) -> int:
        self._n += 1
        return self._n

    async def send(self, user: User, *, text: str | None = None, photo: str | None = None) -> None:
        await _DP.feed_update(self.bot, Update(update_id=self._next(), message=_incoming(user, text=text, photo=photo)))

    async def click(self, user: User, data: str, message: Message) -> None:
        number = self._next()
        query = CallbackQuery(
            id=str(number),
            from_user=user,
            chat_instance="reviews",
            data=data,
            message=message,
        )
        await _DP.feed_update(self.bot, Update(update_id=number, callback_query=query))

    def state(self, user_id: int, chat_id: int | None = None) -> FSMContext:
        return _DP.fsm.get_context(
            bot=self.bot,
            chat_id=user_id if chat_id is None else chat_id,
            user_id=user_id,
        )


@pytest.fixture(autouse=True)
def _clear_review_notices():
    _NOTICES.clear()
    _REVIEW_ALBUMS.clear()
    yield
    _NOTICES.clear()
    _REVIEW_ALBUMS.clear()


@pytest_asyncio.fixture
async def flow(shop_session):
    api = _Api()
    bot = Bot(token=_TOKEN, session=api)
    token = _SESSION.set(shop_session)
    _DP.storage.storage.clear()
    try:
        yield _Flow(bot, api, shop_session)
    finally:
        _SESSION.reset(token)
        _DP.storage.storage.clear()
        await bot.session.close()


def _buyer() -> User:
    return User(id=BUYER_ID, is_bot=False, first_name="Максим", username="maxim")


def _owner() -> User:
    return User(id=OWNER_ID, is_bot=False, first_name="Иван", last_name="Петров")


def _admin() -> User:
    return User(id=ADMIN_ID, is_bot=False, first_name="Ольга")


def _incoming(user: User, *, text: str | None = None, photo: str | None = None) -> Message:
    sizes = None
    if photo is not None:
        sizes = [PhotoSize(file_id=photo, file_unique_id=f"in{photo}", width=8, height=8)]
    return Message(
        message_id=10 + user.id % 1000,
        date=_WHEN,
        chat=Chat(id=user.id, type="private"),
        from_user=user,
        text=text,
        photo=sizes,
    )


def _text_card(chat_id: int, user: User, text: str, message_id: int, markup=None) -> Message:
    return Message(
        message_id=message_id,
        date=_WHEN,
        chat=Chat(id=chat_id, type="private"),
        from_user=user,
        text=text,
        reply_markup=markup,
    )


def _photo_card(
    chat_id: int,
    user: User,
    caption: str,
    file_id: str,
    message_id: int,
    markup=None,
) -> Message:
    return Message(
        message_id=message_id,
        date=_WHEN,
        chat=Chat(id=chat_id, type="private"),
        from_user=user,
        caption=caption,
        photo=[PhotoSize(file_id=file_id, file_unique_id=f"card{message_id}", width=8, height=8)],
        reply_markup=markup,
    )


def _reply_rows(markup) -> list[list[str]]:
    if markup is None:
        return []
    return [[button.text for button in row] for row in markup.keyboard]


def _callbacks(markup) -> list[list[str | None]]:
    if markup is None:
        return []
    return [[button.callback_data for button in row] for row in markup.inline_keyboard]


def _sent_with_action(calls, action: str):
    for call in reversed(calls):
        markup = getattr(call, "reply_markup", None)
        if markup is None or not getattr(markup, "inline_keyboard", None):
            continue
        try:
            _by_action(markup, action)
        except AssertionError:
            continue
        return call
    raise AssertionError(action)


def _by_action(markup, action: str):
    for row in markup.inline_keyboard:
        for button in row:
            if button.callback_data and ReviewCB.unpack(button.callback_data).action == action:
                return button
    raise AssertionError(action)


def _of(calls, kind):
    return [call for call in calls if isinstance(call, kind)]


def _delivery_id(api: _Api, method) -> int:
    for sent, message_id in api.delivered:
        if sent is method:
            return message_id
    raise AssertionError(type(method).__name__)


def _stamp(action: str) -> str:
    mark = "✅ Опубликовано" if action == "approved" else "❌ Отклонено"
    return f"{mark} — Иван Петров, 11.12 14:05"


def _buttons_removed(method) -> bool:
    return "reply_markup" in method.model_fields_set and method.reply_markup is None


async def _staff_env(session: AsyncSession, monkeypatch) -> None:
    monkeypatch.setattr(settings, "owner_ids", [OWNER_ID])
    monkeypatch.setattr(settings, "shop_tz", "Europe/Moscow")
    monkeypatch.setattr("repositories.reviews.datetime", _FrozenDateTime)
    await AdminRepository(session).add(ADMIN_ID, "Ольга", None, OWNER_ID)


async def _reach_preview(flow: _Flow, monkeypatch) -> SendPhoto:
    """Оценка, фото и текст. Превью уже на экране, в базе отзыва ещё нет."""
    await _staff_env(flow.session, monkeypatch)
    buyer = _buyer()
    await flow.send(buyer, text=BTN_REVIEWS)
    await flow.send(buyer, text=BTN_WRITE_REVIEW)
    rating = _sent_with_action(flow.api.calls, "rate")
    await flow.click(
        buyer,
        ReviewCB(action="rate", item_id=5).pack(),
        _sent_text(buyer, rating, flow.api),
    )
    await flow.send(buyer, photo="file-stick")
    await flow.send(buyer, text="Отличная клюшка")
    return next(
        call
        for call in reversed(flow.api.calls)
        if isinstance(call, SendPhoto) and call.chat_id == BUYER_ID
    )


def _preview_card(flow: _Flow, preview: SendPhoto) -> Message:
    buyer = _buyer()
    return _photo_card(
        BUYER_ID,
        buyer,
        preview.caption or "",
        preview.photo if isinstance(preview.photo, str) else "file-stick",
        _delivery_id(flow.api, preview),
        preview.reply_markup,
    )


async def _submit(flow: _Flow, monkeypatch) -> Review:
    """Оценка, одно фото, текст и отправка. Возвращает pending-отзыв."""
    preview = await _reach_preview(flow, monkeypatch)
    buyer = _buyer()
    await flow.click(
        buyer,
        _by_action(preview.reply_markup, "send").callback_data,
        _photo_card(
            BUYER_ID,
            buyer,
            preview.caption or "",
            preview.photo if isinstance(preview.photo, str) else "file-stick",
            _delivery_id(flow.api, preview),
            preview.reply_markup,
        ),
    )
    review = await flow.session.scalar(select(Review).where(Review.user_id == BUYER_ID))
    assert review is not None
    return review


async def _approved(session, user_id: int, name: str, rating: int, text: str, photo: str, created_at: datetime) -> None:
    repo = ReviewRepository(session)
    review = await repo.create_review(user_id, name, rating, text, [photo])
    review.created_at = created_at
    await session.flush()
    assert await repo.moderate(review.id, "approved", OWNER_ID) is not None


def _answer_text(action: str) -> str:
    return _PUBLISHED if action == "approved" else _DECLINED


async def _orders_env(session: AsyncSession, monkeypatch) -> None:
    await _staff_env(session, monkeypatch)
    monkeypatch.setattr("keyboards.shop.datetime", _FrozenDateTime)
    monkeypatch.setattr("handlers.orders.datetime", _FrozenDateTime)


async def _pending_review(
    session: AsyncSession,
    user_id: int,
    name: str,
    rating: int,
    text: str,
    photos: list[str],
    created_at: datetime,
) -> Review:
    review = await ReviewRepository(session).create_review(user_id, name, rating, text, photos)
    review.created_at = created_at
    await session.flush()
    return review


async def _waiting_order(session: AsyncSession, created_at: datetime, stick_id: int = 21) -> UsedOrder:
    stick = UsedStick(
        id=stick_id,
        kind="player",
        grip="left",
        price=Decimal("2500.00"),
        description="Bauer",
        status=UsedStickStatus.RESERVED,
    )
    session.add(stick)
    await session.flush()
    order = UsedOrder(
        stick_id=stick.id,
        customer_id=None,
        status=UsedOrderStatus.WAITING,
        created_at=created_at,
    )
    session.add(order)
    await session.flush()
    return order


def _sent_text(user: User, method: SendMessage, api: _Api) -> Message:
    return _text_card(
        int(method.chat_id),
        user,
        method.text or "",
        _delivery_id(api, method),
        method.reply_markup,
    )


def _media_ids(api: _Api, method: SendMediaGroup) -> list[int]:
    for sent, message_ids in api.media_groups:
        if sent is method:
            return message_ids
    raise AssertionError("media group")


def _targets(markup) -> list[tuple[str, str, int]]:
    found: list[tuple[str, str, int]] = []
    if markup is None:
        return found
    for row in markup.inline_keyboard:
        for button in row:
            data = button.callback_data
            if not data:
                continue
            if data.startswith("rev"):
                unpacked = ReviewCB.unpack(data)
                found.append(("rev", unpacked.action, unpacked.item_id))
            else:
                unpacked = ShopCB.unpack(data)
                found.append(("shp", unpacked.action, unpacked.item_id))
    return found


async def _open_orders(flow: _Flow, user: User) -> SendMessage:
    before = len(flow.api.calls)
    await flow.send(user, text=BTN_ORDERS)
    sent = _of(flow.api.calls[before:], SendMessage)
    assert len(sent) == 1
    assert sent[0].chat_id == user.id
    return sent[0]


def _back_button(markup):
    assert markup is not None
    button = markup.inline_keyboard[-1][0]
    assert button.text == _ORDERS_BACK
    unpacked = ShopCB.unpack(button.callback_data)
    assert unpacked.action == "orders"
    assert unpacked.item_id == 0
    return button


async def test_empty_carousel_has_no_arrows(flow):
    await flow.send(_buyer(), text=BTN_REVIEWS)

    sent = _of(flow.api.calls, SendMessage)
    assert len(sent) == 1
    assert sent[0].chat_id == BUYER_ID
    assert sent[0].text == _EMPTY
    assert _reply_rows(sent[0].reply_markup) == _reply_rows(reviews_reply_kb(has_arrows=False))
    assert await flow.state(BUYER_ID).get_state() == ReviewBrowse.viewing.state


async def test_carousel_turns_pages_without_wrapping(flow):
    repo = ReviewRepository(flow.session)
    await _approved(flow.session, 1, "Старый", 3, "давний", "photo-old", OLDEST)
    await _approved(flow.session, 2, "Средний", 4, "средний", "photo-mid", MIDDLE)
    await _approved(flow.session, 3, "Новый", 5, "свежий", "photo-new", NEWEST)
    waiting = await repo.create_review(4, "Ждёт", 2, "ещё нет", ["photo-wait"])
    rejected = await repo.create_review(5, "Отказ", 1, "не публикуем", ["photo-no"])
    waiting_id = waiting.id
    assert await repo.moderate(rejected.id, "rejected", OWNER_ID) is not None
    flow.session.expire_all()
    newest = await repo.get_approved_by_offset(0)
    middle = await repo.get_approved_by_offset(1)
    oldest = await repo.get_approved_by_offset(2)
    assert newest is not None and middle is not None and oldest is not None
    assert waiting_id not in {newest.id, middle.id, oldest.id}

    buyer = _buyer()
    await flow.send(buyer, text=BTN_REVIEWS)
    opened = _of(flow.api.calls, SendPhoto)
    assert len(opened) == 1
    assert opened[0].caption == format_public_review(newest, page=0, total=3)
    assert opened[0].photo == "photo-new"
    assert _reply_rows(opened[0].reply_markup) == _reply_rows(reviews_reply_kb(has_arrows=True))
    assert await flow.state(BUYER_ID).get_state() == ReviewBrowse.viewing.state
    first_id = _delivery_id(flow.api, opened[0])

    before = len(_of(flow.api.calls, SendPhoto))
    await flow.send(buyer, text=BTN_DECK_PREV)
    assert len(_of(flow.api.calls, SendPhoto)) == before
    assert (await flow.state(BUYER_ID).get_data())["review_page"] == 0

    await flow.send(buyer, text=BTN_DECK_NEXT)
    first = _of(flow.api.calls, SendPhoto)[-1]
    assert first.photo == "photo-mid"
    assert first.caption == format_public_review(middle, page=1, total=3)
    assert first.chat_id == BUYER_ID
    assert _reply_rows(first.reply_markup) == _reply_rows(reviews_reply_kb(has_arrows=True))
    assert any(first_id in list(call.message_ids) for call in _of(flow.api.calls, DeleteMessages))
    assert (await flow.state(BUYER_ID).get_data())["review_page"] == 1

    await flow.send(buyer, text=BTN_DECK_NEXT)
    second = _of(flow.api.calls, SendPhoto)[-1]
    assert second.photo == "photo-old"
    assert second.caption == format_public_review(oldest, page=2, total=3)
    assert (await flow.state(BUYER_ID).get_data())["review_page"] == 2

    before = len(_of(flow.api.calls, SendPhoto))
    await flow.send(buyer, text=BTN_DECK_NEXT)
    assert len(_of(flow.api.calls, SendPhoto)) == before
    assert (await flow.state(BUYER_ID).get_data())["review_page"] == 2

    await flow.send(buyer, text=BTN_DECK_PREV)
    back = _of(flow.api.calls, SendPhoto)[-1]
    assert back.photo == "photo-mid"
    assert back.caption == format_public_review(middle, page=1, total=3)
    assert (await flow.state(BUYER_ID).get_data())["review_page"] == 1
    assert (await flow.state(BUYER_ID).get_data())["review_total"] == 3
    assert await flow.state(BUYER_ID).get_state() == ReviewBrowse.viewing.state


async def test_pending_review_blocks_form(flow):
    repo = ReviewRepository(flow.session)
    await repo.create_review(BUYER_ID, "Максим", 4, "уже жду", ["file-wait"])
    buyer = _buyer()
    await flow.send(buyer, text=BTN_REVIEWS)
    before = len(flow.api.calls)

    await flow.send(buyer, text=BTN_WRITE_REVIEW)

    fresh = flow.api.calls[before:]
    sent = _of(fresh, SendMessage)
    assert len(sent) == 1
    assert sent[0].chat_id == BUYER_ID
    assert sent[0].text == _PENDING
    assert await flow.state(BUYER_ID).get_state() == ReviewBrowse.viewing.state
    assert await repo.has_pending(BUYER_ID) is True
    stored = list(await flow.session.scalars(select(Review)))
    assert len(stored) == 1
    assert stored[0].status == "pending"


async def test_submit_review_notifies_staff(flow, monkeypatch):
    review = await _submit(flow, monkeypatch)

    assert review.user_id == BUYER_ID
    assert review.author_name == "Максим"
    assert review.rating == 5
    assert review.text == "Отличная клюшка"
    assert review.status == "pending"
    assert [photo.file_id for photo in review.photos] == ["file-stick"]
    assert await flow.state(BUYER_ID).get_state() is None
    assert await flow.state(BUYER_ID).get_data() == {}

    preview = [
        method
        for method, _message_id in flow.api.delivered
        if isinstance(method, SendPhoto) and method.chat_id == BUYER_ID
    ]
    assert preview and "Максим" in (preview[-1].caption or "")
    thanks = [call for call in _of(flow.api.calls, SendMessage) if call.text == _THANKS]
    assert len(thanks) == 1
    assert thanks[0].chat_id == BUYER_ID
    assert _reply_rows(thanks[0].reply_markup) == _reply_rows(buyer_menu())
    preview_photo = next(
        method
        for method in reversed(flow.api.calls)
        if isinstance(method, SendPhoto) and method.chat_id == BUYER_ID
    )
    preview_id = _delivery_id(flow.api, preview_photo)
    assert any(preview_id in list(call.message_ids) for call in _of(flow.api.calls, DeleteMessages))

    staff = [
        (method, message_id)
        for method, message_id in flow.api.delivered
        if isinstance(method, SendPhoto) and method.chat_id in {OWNER_ID, ADMIN_ID}
    ]
    assert [method.chat_id for method, _message_id in staff] == [OWNER_ID, ADMIN_ID]
    assert staff[0][0].caption is not None
    assert "Отзыв" in staff[0][0].caption
    assert "@maxim" in staff[0][0].caption
    assert "Отличная клюшка" in staff[0][0].caption
    assert _callbacks(staff[0][0].reply_markup) == _callbacks(review_moderation_kb(review.id))
    notices = moderation_notices(review.id)
    assert [(notice.chat_id, notice.message_id, notice.kind, notice.with_buttons) for notice in notices] == [
        (OWNER_ID, staff[0][1], "photo", True),
        (ADMIN_ID, staff[1][1], "photo", True),
    ]
    assert notices[0].body == staff[0][0].caption


async def test_text_previews_and_only_send_creates_review(flow, monkeypatch):
    """Текст не пишет отзыв в базу: сначала превью с кнопкой send, запись — по ней."""
    preview = await _reach_preview(flow, monkeypatch)
    buyer = _buyer()

    assert await flow.session.scalar(select(Review.id)) is None
    assert await flow.state(BUYER_ID).get_state() == ReviewForm.confirm.state
    data = await flow.state(BUYER_ID).get_data()
    assert data["rating"] == 5
    assert data["text"] == "Отличная клюшка"
    assert data["photo_file_ids"] == ["file-stick"]
    assert preview.chat_id == BUYER_ID
    assert preview.photo == "file-stick"
    assert "Максим" in (preview.caption or "")
    assert "Отличная клюшка" in (preview.caption or "")
    assert _by_action(preview.reply_markup, "send").text == "✅ Отправить"
    assert [ReviewCB.unpack(item).action for row in _callbacks(preview.reply_markup) for item in row if item] == [
        "add_photos",
        "edit_text",
        "cancel",
        "send",
    ]
    prompt = next(
        call
        for call in flow.api.calls
        if isinstance(call, SendMessage) and call.text and "Напишите текст отзыва" in call.text
    )
    assert prompt.parse_mode == "HTML"
    assert "<b>Напишите текст отзыва</b>" in prompt.text
    assert "<blockquote>" in prompt.text
    assert "Ваш опыт поможет другим игрокам с выбором!" in prompt.text
    assert _by_action(prompt.reply_markup, "back_photos")
    assert not any(
        isinstance(method, SendPhoto) and method.chat_id in {OWNER_ID, ADMIN_ID} for method in flow.api.calls
    )
    assert not any(isinstance(method, SendMessage) and method.text == _THANKS for method in flow.api.calls)

    await flow.click(
        buyer,
        _by_action(preview.reply_markup, "send").callback_data,
        _photo_card(
            BUYER_ID,
            buyer,
            preview.caption or "",
            "file-stick",
            _delivery_id(flow.api, preview),
            preview.reply_markup,
        ),
    )

    review = await flow.session.scalar(select(Review).where(Review.user_id == BUYER_ID))
    assert review is not None
    assert review.status == "pending"
    assert review.text == "Отличная клюшка"
    assert await flow.state(BUYER_ID).get_state() is None
    staff = [
        method
        for method in flow.api.calls
        if isinstance(method, SendPhoto) and method.chat_id in {OWNER_ID, ADMIN_ID}
    ]
    assert [method.chat_id for method in staff] == [OWNER_ID, ADMIN_ID]
    thanks = [call for call in _of(flow.api.calls, SendMessage) if call.text == _THANKS]
    assert len(thanks) == 1
    assert thanks[0].chat_id == BUYER_ID


async def test_approved_review_shows_in_buyer_carousel(flow, monkeypatch):
    """После публикации покупатель открывает «⭐ Отзывы» и сразу видит карточку."""
    review = await _submit(flow, monkeypatch)
    review_id = review.id
    owner_card = next(
        (method, message_id)
        for method, message_id in flow.api.delivered
        if isinstance(method, SendPhoto) and method.chat_id == OWNER_ID
    )
    method, message_id = owner_card
    await flow.click(
        _owner(),
        _by_action(method.reply_markup, "approved").callback_data,
        _photo_card(OWNER_ID, _owner(), method.caption, method.photo, message_id, method.reply_markup),
    )
    flow.session.expire_all()
    stored = await ReviewRepository(flow.session).get_by_id(review_id)
    assert stored is not None
    assert stored.status == "approved"

    before = len(flow.api.calls)
    await flow.send(_buyer(), text=BTN_REVIEWS)
    fresh = flow.api.calls[before:]
    opened = _of(fresh, SendPhoto)
    assert len(opened) == 1
    assert opened[0].chat_id == BUYER_ID
    assert opened[0].photo == "file-stick"
    assert opened[0].caption == format_public_review(stored, page=0, total=1)
    assert "Отличная клюшка" in (opened[0].caption or "")
    assert _reply_rows(opened[0].reply_markup) == _reply_rows(reviews_reply_kb(has_arrows=False))


async def test_approval_stays_in_carousel_if_answer_fails(flow, monkeypatch):
    """Ошибка callback.answer после решения не должна прятать уже сохранённый отзыв."""
    review = await _submit(flow, monkeypatch)
    review_id = review.id
    method, message_id = next(
        (sent, sent_id)
        for sent, sent_id in flow.api.delivered
        if isinstance(sent, SendPhoto) and sent.chat_id == OWNER_ID
    )
    flow.api.fail_answer = True
    with pytest.raises(TelegramBadRequest):
        await flow.click(
            _owner(),
            _by_action(method.reply_markup, "approved").callback_data,
            _photo_card(OWNER_ID, _owner(), method.caption, method.photo, message_id, method.reply_markup),
        )
    # Как middleware: необработанная ошибка откатывает ещё открытую транзакцию.
    await flow.session.rollback()
    flow.session.expire_all()
    stored = await ReviewRepository(flow.session).get_by_id(review_id)
    assert stored is not None
    assert stored.status == "approved"

    flow.api.fail_answer = False
    before = len(flow.api.calls)
    await flow.send(_buyer(), text=BTN_REVIEWS)
    opened = _of(flow.api.calls[before:], SendPhoto)
    assert len(opened) == 1
    assert opened[0].chat_id == BUYER_ID
    assert opened[0].caption == format_public_review(stored, page=0, total=1)
    assert _reply_rows(opened[0].reply_markup) == _reply_rows(reviews_reply_kb(has_arrows=False))


@pytest.mark.parametrize("action", ["approved", "rejected"])
async def test_moderation_stamps_notices_without_telling_author(flow, monkeypatch, action):
    review = await _submit(flow, monkeypatch)
    review_id = review.id
    notices = moderation_notices(review_id)
    owner_card = next(
        (method, message_id)
        for method, message_id in flow.api.delivered
        if isinstance(method, SendPhoto) and method.chat_id == OWNER_ID
    )
    method, message_id = owner_card
    before = len(flow.api.calls)
    await flow.click(
        _owner(),
        _by_action(method.reply_markup, action).callback_data,
        _photo_card(OWNER_ID, _owner(), method.caption, method.photo, message_id, method.reply_markup),
    )

    fresh = flow.api.calls[before:]
    edits = _of(fresh, EditMessageCaption)
    assert [(edit.chat_id, edit.message_id) for edit in edits] == [
        (notice.chat_id, notice.message_id) for notice in notices
    ]
    stamp = _stamp(action)
    assert [edit.caption for edit in edits] == [f"{notice.body}\n\n{stamp}" for notice in notices]
    assert all(_buttons_removed(edit) for edit in edits)
    assert len(flow.api.ignored) == 1
    assert flow.api.ignored[0].chat_id == OWNER_ID
    assert flow.api.ignored[0].message_id == message_id
    assert flow.api.ignored[0].caption == f"{method.caption}\n\n{stamp}"
    assert not any(isinstance(call, SendMessage) and call.chat_id == BUYER_ID for call in fresh)
    answers = _of(fresh, AnswerCallbackQuery)
    assert answers[-1].text == _answer_text(action)
    assert not answers[-1].show_alert

    flow.session.expire_all()
    stored = await ReviewRepository(flow.session).get_by_id(review_id)
    assert stored is not None
    assert stored.status == action
    assert stored.moderated_by == OWNER_ID
    assert stored.moderated_at is not None
    if action == "approved":
        assert await ReviewRepository(flow.session).count_approved() == 1
    else:
        assert await ReviewRepository(flow.session).count_approved() == 0


@pytest.mark.parametrize(
    ("action", "photo"),
    [("approved", True), ("rejected", False)],
)
async def test_restart_stamps_pressed_message(flow, monkeypatch, action, photo):
    """После рестарта moderation_notices пуст: штамп пишется на нажатое сообщение."""
    await _staff_env(flow.session, monkeypatch)
    review = await ReviewRepository(flow.session).create_review(
        BUYER_ID,
        "Максим",
        5,
        "Отличная клюшка",
        ["file-stick"],
    )
    review_id = review.id
    assert moderation_notices(review_id) == []
    card_text = "Отзыв\n\nАвтор: Максим"
    markup = review_moderation_kb(review_id)
    if photo:
        message = _photo_card(OWNER_ID, _owner(), card_text, "file-stick", 77, markup)
    else:
        message = _text_card(OWNER_ID, _owner(), card_text, 77, markup)

    await flow.click(_owner(), ReviewCB(action=action, item_id=review_id).pack(), message)

    stamp = _stamp(action)
    kind = EditMessageCaption if photo else EditMessageText
    edits = _of(flow.api.calls, kind)
    assert len(edits) == 1
    assert edits[0].chat_id == OWNER_ID
    assert edits[0].message_id == 77
    body = edits[0].caption if photo else edits[0].text
    assert body == f"{card_text}\n\n{stamp}"
    assert _buttons_removed(edits[0])
    assert flow.api.ignored == []
    assert _of(flow.api.calls, EditMessageText if photo else EditMessageCaption) == []
    assert not any(
        isinstance(call, SendMessage) and call.chat_id == BUYER_ID for call in flow.api.calls
    )
    assert _of(flow.api.calls, AnswerCallbackQuery)[-1].text == _answer_text(action)

    flow.session.expire_all()
    stored = await ReviewRepository(flow.session).get_by_id(review_id)
    assert stored is not None
    assert stored.status == action
    assert stored.moderated_by == OWNER_ID


async def test_second_click_alerts_and_keeps_status(flow, monkeypatch):
    review = await _submit(flow, monkeypatch)
    review_id = review.id
    owner_card = next(
        (method, message_id)
        for method, message_id in flow.api.delivered
        if isinstance(method, SendPhoto) and method.chat_id == OWNER_ID
    )
    method, message_id = owner_card
    await flow.click(
        _owner(),
        _by_action(method.reply_markup, "approved").callback_data,
        _photo_card(OWNER_ID, _owner(), method.caption, method.photo, message_id, method.reply_markup),
    )
    flow.session.expire_all()
    approved = await ReviewRepository(flow.session).get_by_id(review_id)
    assert approved is not None
    moderated_at = approved.moderated_at
    before = len(flow.api.calls)

    await flow.click(
        _admin(),
        ReviewCB(action="rejected", item_id=review_id).pack(),
        _text_card(ADMIN_ID, _admin(), "Отзыв", 90, review_moderation_kb(review_id)),
    )

    fresh = flow.api.calls[before:]
    answers = _of(fresh, AnswerCallbackQuery)
    assert len(answers) == 1
    assert answers[0].text == _ALREADY
    assert answers[0].show_alert is True
    dropped = _of(fresh, EditMessageReplyMarkup)
    assert len(dropped) == 1
    assert dropped[0].chat_id == ADMIN_ID
    assert dropped[0].message_id == 90
    assert _buttons_removed(dropped[0])
    assert _of(fresh, (EditMessageCaption, EditMessageText, SendMessage)) == []
    flow.session.expire_all()
    stored = await ReviewRepository(flow.session).get_by_id(review_id)
    assert stored is not None
    assert stored.status == "approved"
    assert stored.moderated_by == OWNER_ID
    assert stored.moderated_at == moderated_at


async def test_blocked_author_does_not_undo_moderation(flow, monkeypatch):
    review = await _submit(flow, monkeypatch)
    review_id = review.id
    method, message_id = next(
        (sent, sent_id)
        for sent, sent_id in flow.api.delivered
        if isinstance(sent, SendPhoto) and sent.chat_id == OWNER_ID
    )
    flow.api.forbidden.add(BUYER_ID)
    before = len(flow.api.calls)

    await flow.click(
        _owner(),
        _by_action(method.reply_markup, "approved").callback_data,
        _photo_card(OWNER_ID, _owner(), method.caption, method.photo, message_id, method.reply_markup),
    )

    assert flow.api.blocked == []
    fresh = flow.api.calls[before:]
    assert _of(fresh, EditMessageCaption)
    assert _of(fresh, AnswerCallbackQuery)[-1].text == _PUBLISHED
    assert not any(isinstance(call, SendMessage) and call.chat_id == BUYER_ID for call in fresh)
    flow.session.expire_all()
    stored = await ReviewRepository(flow.session).get_by_id(review_id)
    assert stored is not None
    assert stored.status == "approved"
    assert stored.moderated_by == OWNER_ID


async def test_edit_error_does_not_undo_moderation(flow, monkeypatch):
    await _staff_env(flow.session, monkeypatch)
    review = await ReviewRepository(flow.session).create_review(
        BUYER_ID,
        "Максим",
        5,
        "Отличная клюшка",
        ["file-stick"],
    )
    review_id = review.id
    flow.api.fail_edits = True
    message = _photo_card(
        OWNER_ID,
        _owner(),
        "Отзыв",
        "file-stick",
        77,
        review_moderation_kb(review_id),
    )

    await flow.click(_owner(), ReviewCB(action="rejected", item_id=review_id).pack(), message)

    assert len(flow.api.failed) == 1
    assert flow.api.failed[0].caption == f"Отзыв\n\n{_stamp('rejected')}"
    assert _of(flow.api.calls, AnswerCallbackQuery)[-1].text == _DECLINED
    assert not any(
        isinstance(call, SendMessage) and call.chat_id == BUYER_ID for call in flow.api.calls
    )
    flow.session.expire_all()
    stored = await ReviewRepository(flow.session).get_by_id(review_id)
    assert stored is not None
    assert stored.status == "rejected"
    assert stored.moderated_by == OWNER_ID


async def test_buyer_cannot_moderate(flow, monkeypatch):
    monkeypatch.setattr(settings, "owner_ids", [OWNER_ID])
    review = await ReviewRepository(flow.session).create_review(
        BUYER_ID,
        "Максим",
        5,
        "Отличная клюшка",
        ["file-stick"],
    )
    review_id = review.id
    await flow.click(
        _buyer(),
        ReviewCB(action="approved", item_id=review_id).pack(),
        _text_card(BUYER_ID, _buyer(), "Отзыв", 40, review_moderation_kb(review_id)),
    )

    assert flow.api.calls == []
    flow.session.expire_all()
    stored = await ReviewRepository(flow.session).get_by_id(review_id)
    assert stored is not None
    assert stored.status == "pending"
    assert stored.moderated_by is None


async def test_deck_buttons_outside_reviews_are_ignored(flow):
    """‹ и › без ленты никто не забирает. «Выйти» без состояния — меню покупателя.

    Так бывает после рестарта: MemoryStorage пуст, а старая кнопка ещё на экране.
    """
    buyer = _buyer()
    await flow.send(buyer, text=BTN_DECK_PREV)
    await flow.send(buyer, text=BTN_DECK_NEXT)
    assert flow.api.calls == []
    assert await flow.state(BUYER_ID).get_state() is None

    await flow.send(buyer, text=BTN_DECK_EXIT)
    menu = _of(flow.api.calls, SendMessage)
    assert len(menu) == 1
    assert menu[0].text == SWITCH_TEXT
    assert menu[0].chat_id == BUYER_ID
    assert _reply_rows(menu[0].reply_markup) == _reply_rows(buyer_menu())
    assert await flow.state(BUYER_ID).get_state() is None


async def test_exit_from_live_used_deck_drops_cards(flow):
    """Живая колода: «Выйти» стирает карточки клюшек и открывает меню покупателя."""
    buyer = _buyer()
    ctx = flow.state(BUYER_ID)
    await ctx.set_data({"deck_stage": "deck", "album_ids": [77, 78]})

    await flow.send(buyer, text=BTN_DECK_EXIT)

    deleted = {call.message_id for call in _of(flow.api.calls, DeleteMessage)}
    assert deleted == {77, 78}
    menu = _of(flow.api.calls, SendMessage)
    assert len(menu) == 1
    assert menu[0].text == SWITCH_TEXT
    assert _reply_rows(menu[0].reply_markup) == _reply_rows(buyer_menu())
    assert await ctx.get_state() is None
    assert await ctx.get_data() == {}


async def test_carousel_buttons_are_not_taken_by_used_deck(flow):
    """В порядке bot.py (отзывы, затем б/у) лента сама листается и закрывается.

    Колода б/у слушает те же «‹» и «›» без состояния. Если она стоит выше,
    страница не меняется.
    """
    assert _DP.sub_routers.index(reviews_router) < _DP.sub_routers.index(used_router)
    await _approved(flow.session, 1, "Старый", 3, "давний", "photo-old", OLDEST)
    await _approved(flow.session, 2, "Новый", 5, "свежий", "photo-new", NEWEST)
    repo = ReviewRepository(flow.session)
    flow.session.expire_all()
    newest = await repo.get_approved_by_offset(0)
    oldest = await repo.get_approved_by_offset(1)
    assert newest is not None and oldest is not None

    buyer = _buyer()
    await flow.send(buyer, text=BTN_REVIEWS)
    assert await flow.state(BUYER_ID).get_state() == ReviewBrowse.viewing.state
    assert (await flow.state(BUYER_ID).get_data())["review_page"] == 0

    await flow.send(buyer, text=BTN_DECK_NEXT)
    nxt = _of(flow.api.calls, SendPhoto)[-1]
    assert nxt.photo == "photo-old"
    assert nxt.caption == format_public_review(oldest, page=1, total=2)
    assert _reply_rows(nxt.reply_markup) == _reply_rows(reviews_reply_kb(has_arrows=True))
    assert (await flow.state(BUYER_ID).get_data())["review_page"] == 1

    await flow.send(buyer, text=BTN_DECK_PREV)
    prev = _of(flow.api.calls, SendPhoto)[-1]
    assert prev.photo == "photo-new"
    assert prev.caption == format_public_review(newest, page=0, total=2)
    assert await flow.state(BUYER_ID).get_state() == ReviewBrowse.viewing.state
    assert (await flow.state(BUYER_ID).get_data())["review_page"] == 0

    before = len(flow.api.calls)
    await flow.send(buyer, text=BTN_DECK_EXIT)
    menu = _of(flow.api.calls[before:], SendMessage)
    assert len(menu) == 1
    assert menu[0].text == SWITCH_TEXT
    assert menu[0].chat_id == BUYER_ID
    assert _reply_rows(menu[0].reply_markup) == _reply_rows(buyer_menu())
    assert await flow.state(BUYER_ID).get_state() is None
    assert not any(
        isinstance(call, SendMessage)
        and call.text in {"Это начало.", "Это конец колоды.", "Это единственная."}
        for call in flow.api.calls
    )


async def test_exit_from_carousel_drops_card_and_opens_menu(flow):
    await _approved(flow.session, 1, "Новый", 5, "свежий", "photo-new", NEWEST)
    buyer = _buyer()
    await flow.send(buyer, text=BTN_REVIEWS)
    opened = _of(flow.api.calls, SendPhoto)[-1]
    opened_id = _delivery_id(flow.api, opened)
    before = len(flow.api.calls)

    await flow.send(buyer, text=BTN_DECK_EXIT)

    fresh = flow.api.calls[before:]
    assert any(opened_id in list(call.message_ids) for call in _of(fresh, DeleteMessages))
    menu = _of(fresh, SendMessage)
    assert len(menu) == 1
    assert menu[0].text == SWITCH_TEXT
    assert menu[0].chat_id == BUYER_ID
    assert _reply_rows(menu[0].reply_markup) == _reply_rows(buyer_menu())
    assert await flow.state(BUYER_ID).get_state() is None
    assert await flow.state(BUYER_ID).get_data() == {}


async def test_exit_from_form_clears_draft(flow):
    buyer = _buyer()
    await flow.send(buyer, text=BTN_REVIEWS)
    await flow.send(buyer, text=BTN_WRITE_REVIEW)
    rating = _sent_with_action(flow.api.calls, "rate")
    rating_id = _delivery_id(flow.api, rating)
    assert await flow.state(BUYER_ID).get_state() == ReviewForm.rating.state
    before = len(flow.api.calls)

    await flow.send(buyer, text=BTN_DECK_EXIT)

    fresh = flow.api.calls[before:]
    assert any(rating_id in list(call.message_ids) for call in _of(fresh, DeleteMessages))
    menu = _of(fresh, SendMessage)
    assert len(menu) == 1
    assert menu[0].text == SWITCH_TEXT
    assert _reply_rows(menu[0].reply_markup) == _reply_rows(buyer_menu())
    assert await flow.state(BUYER_ID).get_state() is None


async def test_back_rating_returns_to_score(flow):
    buyer = _buyer()
    await flow.send(buyer, text=BTN_REVIEWS)
    await flow.send(buyer, text=BTN_WRITE_REVIEW)
    rating = _sent_with_action(flow.api.calls, "rate")
    await flow.click(
        buyer,
        ReviewCB(action="rate", item_id=4).pack(),
        _sent_text(buyer, rating, flow.api),
    )
    assert await flow.state(BUYER_ID).get_state() == ReviewForm.photos.state
    data = await flow.state(BUYER_ID).get_data()
    assert data["rating"] == 4
    assert data["adding_photos"] is False
    photos_step = _of(flow.api.calls, EditMessageText)[-1]
    assert photos_step.parse_mode == "HTML"
    assert photos_step.text == (
        "📸 <b>Прикрепите фото к отзыву</b>\n\n"
        "<blockquote>Отправьте от <b>1 до 10 фотографий</b> вашего заказа "
        "(можно одним снимком или сразу альбомом).</blockquote>"
    )
    assert _callbacks(photos_step.reply_markup) == _callbacks(
        review_photos_step_kb(can_finish_add=False)
    )
    await flow.click(
        buyer,
        ReviewCB(action="back_rating").pack(),
        _text_card(
            BUYER_ID,
            buyer,
            photos_step.text or "",
            photos_step.message_id,
            photos_step.reply_markup,
        ),
    )
    assert await flow.state(BUYER_ID).get_state() == ReviewForm.rating.state
    back = _of(flow.api.calls, EditMessageText)[-1]
    assert back.text == "Оцени от 1 до 5."
    assert _by_action(back.reply_markup, "rate")
    assert _by_action(back.reply_markup, "cancel")


async def test_back_photos_returns_to_photo_step(flow):
    buyer = _buyer()
    await flow.send(buyer, text=BTN_REVIEWS)
    await flow.send(buyer, text=BTN_WRITE_REVIEW)
    rating = _sent_with_action(flow.api.calls, "rate")
    await flow.click(
        buyer,
        ReviewCB(action="rate", item_id=5).pack(),
        _sent_text(buyer, rating, flow.api),
    )
    await flow.send(buyer, photo="file-stick")
    prompt = next(
        call
        for call in flow.api.calls
        if isinstance(call, SendMessage) and call.text and "Напишите текст отзыва" in call.text
    )
    await flow.click(
        buyer,
        ReviewCB(action="back_photos").pack(),
        _sent_text(buyer, prompt, flow.api),
    )
    assert await flow.state(BUYER_ID).get_state() == ReviewForm.photos.state
    data = await flow.state(BUYER_ID).get_data()
    assert data["photo_file_ids"] == ["file-stick"]
    assert data["adding_photos"] is False
    edited = _of(flow.api.calls, EditMessageText)[-1]
    assert edited.parse_mode == "HTML"
    assert edited.text == (
        "📸 <b>Прикрепите фото к отзыву</b>\n\n"
        "<blockquote>Отправьте от <b>1 до 10 фотографий</b> вашего заказа "
        "(можно одним снимком или сразу альбомом).</blockquote>"
    )
    assert _callbacks(edited.reply_markup) == _callbacks(review_photos_step_kb(can_finish_add=False))


async def test_add_photos_appends_and_previews(flow, monkeypatch):
    preview = await _reach_preview(flow, monkeypatch)
    buyer = _buyer()
    preview_id = _delivery_id(flow.api, preview)
    await flow.click(
        buyer,
        _by_action(preview.reply_markup, "add_photos").callback_data,
        _preview_card(flow, preview),
    )
    assert await flow.state(BUYER_ID).get_state() == ReviewForm.photos.state
    assert (await flow.state(BUYER_ID).get_data())["adding_photos"] is True
    ask = _sent_with_action(flow.api.calls, "to_preview")
    assert ask.parse_mode == "HTML"
    assert ask.text == (
        "📸 <b>Прикрепите фото к отзыву</b>\n\n"
        "<blockquote>Отправьте от <b>1 до 10 фотографий</b> вашего заказа "
        "(можно одним снимком или сразу альбомом).</blockquote>"
    )
    assert _callbacks(ask.reply_markup) == _callbacks(review_photos_step_kb(can_finish_add=True))

    await flow.send(buyer, photo="file-extra")

    data = await flow.state(BUYER_ID).get_data()
    assert data["photo_file_ids"] == ["file-stick", "file-extra"]
    assert data["text"] == "Отличная клюшка"
    assert data["adding_photos"] is False
    assert await flow.state(BUYER_ID).get_state() == ReviewForm.confirm.state
    group = _of(flow.api.calls, SendMediaGroup)[-1]
    assert group.chat_id == BUYER_ID
    assert [item.media for item in group.media] == ["file-stick", "file-extra"]
    card = _sent_with_action(flow.api.calls, "send")
    assert "Отличная клюшка" in (card.text or "")
    assert _by_action(card.reply_markup, "add_photos")
    assert any(preview_id in list(call.message_ids) for call in _of(flow.api.calls, DeleteMessages))


async def test_to_preview_without_new_photo_keeps_draft(flow, monkeypatch):
    preview = await _reach_preview(flow, monkeypatch)
    buyer = _buyer()
    await flow.click(
        buyer,
        _by_action(preview.reply_markup, "add_photos").callback_data,
        _preview_card(flow, preview),
    )
    ask = _sent_with_action(flow.api.calls, "to_preview")
    await flow.click(
        buyer,
        ReviewCB(action="to_preview").pack(),
        _sent_text(buyer, ask, flow.api),
    )
    data = await flow.state(BUYER_ID).get_data()
    assert data["photo_file_ids"] == ["file-stick"]
    assert data["text"] == "Отличная клюшка"
    assert await flow.state(BUYER_ID).get_state() == ReviewForm.confirm.state
    shown = [call for call in flow.api.calls if isinstance(call, SendPhoto) and call.chat_id == BUYER_ID]
    assert shown[-1].photo == "file-stick"
    assert "Отличная клюшка" in (shown[-1].caption or "")
    assert _by_action(shown[-1].reply_markup, "send")


async def test_edit_text_keeps_photos(flow, monkeypatch):
    preview = await _reach_preview(flow, monkeypatch)
    buyer = _buyer()
    await flow.click(
        buyer,
        _by_action(preview.reply_markup, "edit_text").callback_data,
        _preview_card(flow, preview),
    )
    assert await flow.state(BUYER_ID).get_state() == ReviewForm.text.state
    assert (await flow.state(BUYER_ID).get_data())["editing_text"] is True
    assert (await flow.state(BUYER_ID).get_data())["photo_file_ids"] == ["file-stick"]
    prompt = next(
        call
        for call in reversed(flow.api.calls)
        if isinstance(call, SendMessage) and call.text and "Напишите текст отзыва" in call.text
    )
    assert _by_action(prompt.reply_markup, "to_preview")

    await flow.send(buyer, text="Новая формулировка")

    data = await flow.state(BUYER_ID).get_data()
    assert data["photo_file_ids"] == ["file-stick"]
    assert data["text"] == "Новая формулировка"
    assert await flow.state(BUYER_ID).get_state() == ReviewForm.confirm.state
    shown = [call for call in flow.api.calls if isinstance(call, SendPhoto) and call.chat_id == BUYER_ID]
    assert shown[-1].photo == "file-stick"
    assert "Новая формулировка" in (shown[-1].caption or "")
    assert "Отличная клюшка" not in (shown[-1].caption or "")


async def test_cancel_draft_clears_preview_and_opens_menu(flow, monkeypatch):
    preview = await _reach_preview(flow, monkeypatch)
    preview_id = _delivery_id(flow.api, preview)
    buyer = _buyer()
    before = len(flow.api.calls)

    await flow.click(
        buyer,
        _by_action(preview.reply_markup, "cancel").callback_data,
        _preview_card(flow, preview),
    )

    fresh = flow.api.calls[before:]
    assert any(preview_id in list(call.message_ids) for call in _of(fresh, DeleteMessages))
    assert _of(fresh, DeleteMessage)
    menu = [call for call in _of(fresh, SendMessage) if call.text == SWITCH_TEXT]
    assert len(menu) == 1
    assert menu[0].chat_id == BUYER_ID
    assert _reply_rows(menu[0].reply_markup) == _reply_rows(buyer_menu())
    assert await flow.state(BUYER_ID).get_state() is None
    assert await flow.session.scalar(select(Review.id)) is None


async def test_cancel_on_rating_returns_to_menu(flow):
    buyer = _buyer()
    await flow.send(buyer, text=BTN_REVIEWS)
    await flow.send(buyer, text=BTN_WRITE_REVIEW)
    rating = _sent_with_action(flow.api.calls, "rate")
    await flow.click(
        buyer,
        _by_action(rating.reply_markup, "cancel").callback_data,
        _sent_text(buyer, rating, flow.api),
    )
    assert await flow.state(BUYER_ID).get_state() is None
    menu = [call for call in _of(flow.api.calls, SendMessage) if call.text == SWITCH_TEXT]
    assert len(menu) == 1
    assert _reply_rows(menu[0].reply_markup) == _reply_rows(buyer_menu())
    assert await flow.session.scalar(select(Review.id)) is None


async def test_add_photos_stops_at_album_limit(flow, monkeypatch):
    preview = await _reach_preview(flow, monkeypatch)
    buyer = _buyer()
    state = flow.state(BUYER_ID)
    data = await state.get_data()
    data["photo_file_ids"] = [f"file-{index}" for index in range(10)]
    await state.set_data(data)
    before = len(flow.api.calls)

    await flow.click(
        buyer,
        ReviewCB(action="add_photos").pack(),
        _preview_card(flow, preview),
    )

    assert await flow.state(BUYER_ID).get_state() == ReviewForm.confirm.state
    assert _of(flow.api.calls[before:], SendMessage) == []
    assert (await flow.state(BUYER_ID).get_data())["photo_file_ids"] == [
        f"file-{index}" for index in range(10)
    ]


async def test_notify_staff_skips_missing_chat(flow, monkeypatch, caplog):
    flow.api.missing.add(OWNER_ID)
    with caplog.at_level(logging.WARNING, logger="handlers.reviews"):
        review = await _submit(flow, monkeypatch)

    assert review.status == "pending"
    staff = [
        method.chat_id
        for method in flow.api.calls
        if isinstance(method, SendPhoto) and method.chat_id in {OWNER_ID, ADMIN_ID}
    ]
    assert staff == [ADMIN_ID]
    assert [notice.chat_id for notice in moderation_notices(review.id)] == [ADMIN_ID]
    assert any(
        "chat not found" in record.message and str(OWNER_ID) in record.message
        for record in caplog.records
    )
    thanks = [call for call in _of(flow.api.calls, SendMessage) if call.text == _THANKS]
    assert len(thanks) == 1
    assert thanks[0].chat_id == BUYER_ID


async def test_orders_list_shows_pending_reviews_with_orders(flow, monkeypatch):
    """В «Заявках» pending-отзыв стоит в одном списке с заявкой, старые сверху.

    Опубликованный отзыв в кнопки не попадает.
    """
    await _orders_env(flow.session, monkeypatch)
    await _approved(flow.session, 601, "Опубликован", 5, "уже в ленте", "photo-ok", _HIDDEN_AT)
    review = await _pending_review(
        flow.session,
        BUYER_ID,
        "Максим",
        5,
        "Отличная клюшка",
        ["file-stick"],
        _REVIEW_OLD,
    )
    order = await _waiting_order(flow.session, _ORDER_AT)
    review_id = review.id
    order_id = order.id
    flow.session.expire_all()

    opened = await _open_orders(flow, _owner())

    assert opened.text == "Заявок: 1, отзывов: 1. Старые сверху."
    views = await OrdersRepository(flow.session).waiting()
    pending = await ReviewRepository(flow.session).list_pending()
    assert [(view.kind, view.order_id) for view in views] == [("used", order_id)]
    assert [item.id for item in pending] == [review_id]
    assert _callbacks(opened.reply_markup) == _callbacks(
        orders_list_keyboard(views, pending_reviews=pending)
    )
    rows = opened.reply_markup.inline_keyboard
    assert rows[0][0].text == f"⭐ Отзыв #{review_id} · Максим (5⭐)"
    assert _targets(opened.reply_markup) == [
        ("rev", "open", review_id),
        ("shp", "uo_open", order_id),
    ]
    assert all("Опубликован" not in button.text for row in rows for button in row)


async def test_orders_list_shows_pending_reviews_without_orders(flow, monkeypatch):
    """Активных заявок нет — в «Заявках» остаются только ожидающие отзывы, старые сверху."""
    await _orders_env(flow.session, monkeypatch)
    await _approved(flow.session, 601, "Опубликован", 5, "уже в ленте", "photo-ok", _HIDDEN_AT)
    rejected = await _pending_review(
        flow.session,
        602,
        "Отказ",
        1,
        "не публикуем",
        ["photo-no"],
        _HIDDEN_AT,
    )
    assert await ReviewRepository(flow.session).moderate(rejected.id, "rejected", OWNER_ID) is not None
    older = await _pending_review(
        flow.session,
        603,
        "Старый",
        4,
        "давний",
        ["photo-old"],
        _REVIEW_OLD,
    )
    newer = await _pending_review(
        flow.session,
        604,
        "Новый",
        5,
        "свежий",
        ["photo-new"],
        _REVIEW_NEW,
    )
    older_id = older.id
    newer_id = newer.id
    flow.session.expire_all()

    opened = await _open_orders(flow, _owner())

    assert await OrdersRepository(flow.session).waiting() == []
    pending = await ReviewRepository(flow.session).list_pending()
    assert [item.id for item in pending] == [older_id, newer_id]
    assert opened.text == "Отзывов: 2. Старые сверху."
    rows = opened.reply_markup.inline_keyboard
    assert [button.text for row in rows for button in row] == [
        f"⭐ Отзыв #{older_id} · Старый (4⭐)",
        f"⭐ Отзыв #{newer_id} · Новый (5⭐)",
    ]
    assert _targets(opened.reply_markup) == [
        ("rev", "open", older_id),
        ("rev", "open", newer_id),
    ]
    assert _callbacks(opened.reply_markup) == _callbacks(
        orders_list_keyboard([], pending_reviews=pending)
    )


async def test_open_review_from_orders_shows_moderation_card(flow, monkeypatch):
    """Кнопка отзыва из «Заявок» открывает карточку модерации с «« Заявки»."""
    await _orders_env(flow.session, monkeypatch)
    review = await _pending_review(
        flow.session,
        BUYER_ID,
        "Максим",
        5,
        "Отличная клюшка",
        ["file-stick"],
        _REVIEW_OLD,
    )
    review_id = review.id
    flow.session.expire_all()
    owner = _owner()
    opened = await _open_orders(flow, owner)
    list_id = _delivery_id(flow.api, opened)
    before = len(flow.api.calls)

    await flow.click(
        owner,
        ReviewCB(action="open", item_id=review_id).pack(),
        _sent_text(owner, opened, flow.api),
    )

    fresh = flow.api.calls[before:]
    answers = _of(fresh, AnswerCallbackQuery)
    assert len(answers) == 1
    assert not answers[0].text
    assert not answers[0].show_alert
    deleted = _of(fresh, DeleteMessage)
    assert len(deleted) == 1
    assert deleted[0].chat_id == OWNER_ID
    assert deleted[0].message_id == list_id
    photos = _of(fresh, SendPhoto)
    assert len(photos) == 1
    stored = await ReviewRepository(flow.session).get_by_id(review_id)
    assert stored is not None
    assert photos[0].chat_id == OWNER_ID
    assert photos[0].photo == "file-stick"
    assert photos[0].caption == format_moderation_review(stored)
    assert "Автор: Максим" in (photos[0].caption or "")
    assert "Отличная клюшка" in (photos[0].caption or "")
    assert photos[0].parse_mode == "HTML"
    assert _callbacks(photos[0].reply_markup) == _callbacks(
        review_moderation_kb(review_id, back_to_orders=True)
    )
    _back_button(photos[0].reply_markup)
    assert _of(fresh, (SendMessage, SendMediaGroup)) == []
    assert _REVIEW_ALBUMS == {}


async def test_open_review_album_from_orders(flow, monkeypatch):
    """Альбом из нескольких фото: подпись на первом кадре, кнопки и «« Заявки» — следующим сообщением."""
    await _orders_env(flow.session, monkeypatch)
    review = await _pending_review(
        flow.session,
        BUYER_ID,
        "Максим",
        5,
        "Три фото",
        ["file-1", "file-2", "file-3"],
        _REVIEW_OLD,
    )
    review_id = review.id
    flow.session.expire_all()
    owner = _owner()
    opened = await _open_orders(flow, owner)
    list_id = _delivery_id(flow.api, opened)
    before = len(flow.api.calls)

    await flow.click(
        owner,
        ReviewCB(action="open", item_id=review_id).pack(),
        _sent_text(owner, opened, flow.api),
    )

    fresh = flow.api.calls[before:]
    answers = _of(fresh, AnswerCallbackQuery)
    assert len(answers) == 1
    assert not answers[0].show_alert
    deleted = _of(fresh, DeleteMessage)
    assert [(call.chat_id, call.message_id) for call in deleted] == [(OWNER_ID, list_id)]
    groups = _of(fresh, SendMediaGroup)
    assert len(groups) == 1
    assert groups[0].chat_id == OWNER_ID
    stored = await ReviewRepository(flow.session).get_by_id(review_id)
    assert stored is not None
    card = format_moderation_review(stored)
    assert [item.media for item in groups[0].media] == ["file-1", "file-2", "file-3"]
    assert groups[0].media[0].caption == card
    assert groups[0].media[0].parse_mode == "HTML"
    assert [item.caption for item in groups[0].media[1:]] == [None, None]
    buttons = [call for call in _of(fresh, SendMessage) if call.chat_id == OWNER_ID]
    assert len(buttons) == 1
    assert buttons[0].text == _ALBUM_BUTTONS
    assert _callbacks(buttons[0].reply_markup) == _callbacks(
        review_moderation_kb(review_id, back_to_orders=True)
    )
    _back_button(buttons[0].reply_markup)
    anchor_id = _delivery_id(flow.api, buttons[0])
    frames = _media_ids(flow.api, groups[0])
    assert len(frames) == 3
    assert _REVIEW_ALBUMS == {(OWNER_ID, anchor_id): frames}


async def test_processed_review_from_orders_alerts_and_refreshes(flow, monkeypatch):
    """Кнопка отзыва, который уже не pending, даёт алерт и заново рисует список заявок."""
    await _orders_env(flow.session, monkeypatch)
    gone = await _pending_review(
        flow.session,
        601,
        "Первый",
        5,
        "уже решили",
        ["file-gone"],
        _REVIEW_OLD,
    )
    kept = await _pending_review(
        flow.session,
        602,
        "Второй",
        4,
        "ещё ждёт",
        ["file-keep"],
        _REVIEW_NEW,
    )
    order = await _waiting_order(flow.session, _ORDER_AT)
    gone_id = gone.id
    kept_id = kept.id
    order_id = order.id
    flow.session.expire_all()
    owner = _owner()
    opened = await _open_orders(flow, owner)
    assert _targets(opened.reply_markup) == [
        ("rev", "open", gone_id),
        ("rev", "open", kept_id),
        ("shp", "uo_open", order_id),
    ]
    assert opened.text == "Заявок: 1, отзывов: 2. Старые сверху."
    assert await ReviewRepository(flow.session).moderate(gone_id, "approved", OWNER_ID) is not None
    flow.session.expire_all()
    before = len(flow.api.calls)

    await flow.click(
        owner,
        ReviewCB(action="open", item_id=gone_id).pack(),
        _sent_text(owner, opened, flow.api),
    )

    fresh = flow.api.calls[before:]
    answers = _of(fresh, AnswerCallbackQuery)
    assert len(answers) == 1
    assert answers[0].text == _ALREADY
    assert answers[0].show_alert is True
    assert _of(fresh, (SendPhoto, SendMediaGroup, SendMessage, DeleteMessage)) == []
    edits = _of(fresh, EditMessageText)
    assert len(edits) == 1
    assert edits[0].chat_id == OWNER_ID
    assert edits[0].message_id == _delivery_id(flow.api, opened)
    assert edits[0].text == "Заявок: 1, отзывов: 1. Старые сверху."
    pending = await ReviewRepository(flow.session).list_pending()
    views = await OrdersRepository(flow.session).waiting()
    assert [item.id for item in pending] == [kept_id]
    assert _callbacks(edits[0].reply_markup) == _callbacks(
        orders_list_keyboard(views, pending_reviews=pending)
    )
    assert _targets(edits[0].reply_markup) == [
        ("rev", "open", kept_id),
        ("shp", "uo_open", order_id),
    ]
    stored = await ReviewRepository(flow.session).get_by_id(gone_id)
    assert stored is not None
    assert stored.status == "approved"


async def test_back_from_review_returns_to_updated_orders(flow, monkeypatch):
    """«« Заявки» с карточки одного фото возвращает свежий список, без этого отзыва."""
    await _orders_env(flow.session, monkeypatch)
    review = await _pending_review(
        flow.session,
        BUYER_ID,
        "Максим",
        5,
        "Отличная клюшка",
        ["file-stick"],
        _REVIEW_OLD,
    )
    order = await _waiting_order(flow.session, _ORDER_AT)
    review_id = review.id
    order_id = order.id
    flow.session.expire_all()
    owner = _owner()
    opened = await _open_orders(flow, owner)
    before_open = len(flow.api.calls)
    await flow.click(
        owner,
        ReviewCB(action="open", item_id=review_id).pack(),
        _sent_text(owner, opened, flow.api),
    )
    photo = _of(flow.api.calls[before_open:], SendPhoto)[-1]
    card = _photo_card(
        OWNER_ID,
        owner,
        photo.caption or "",
        photo.photo if isinstance(photo.photo, str) else "file-stick",
        _delivery_id(flow.api, photo),
        photo.reply_markup,
    )
    assert await ReviewRepository(flow.session).moderate(review_id, "approved", OWNER_ID) is not None
    flow.session.expire_all()
    before = len(flow.api.calls)

    await flow.click(owner, _back_button(photo.reply_markup).callback_data, card)

    fresh = flow.api.calls[before:]
    kinds = [type(call) for call in fresh]
    assert kinds.index(AnswerCallbackQuery) < kinds.index(DeleteMessage)
    assert kinds.index(DeleteMessage) < kinds.index(SendMessage)
    answers = _of(fresh, AnswerCallbackQuery)
    assert len(answers) == 1
    assert not answers[0].text
    assert not answers[0].show_alert
    deleted = _of(fresh, DeleteMessage)
    assert [(call.chat_id, call.message_id) for call in deleted] == [(OWNER_ID, card.message_id)]
    assert _of(fresh, DeleteMessages) == []
    sent = _of(fresh, SendMessage)
    assert len(sent) == 1
    assert sent[0].chat_id == OWNER_ID
    assert sent[0].text == "Заявок: 1. Старые сверху."
    views = await OrdersRepository(flow.session).waiting()
    assert _callbacks(sent[0].reply_markup) == _callbacks(orders_list_keyboard(views))
    assert _targets(sent[0].reply_markup) == [("shp", "uo_open", order_id)]
    assert _REVIEW_ALBUMS == {}
    stored = await ReviewRepository(flow.session).get_by_id(review_id)
    assert stored is not None
    assert stored.status == "approved"


async def test_back_from_review_album_drops_frames(flow, monkeypatch):
    """«« Заявки» с альбома стирает кадры и подменяет сообщение с кнопками свежим списком."""
    await _orders_env(flow.session, monkeypatch)
    review = await _pending_review(
        flow.session,
        BUYER_ID,
        "Максим",
        5,
        "Три фото",
        ["file-1", "file-2", "file-3"],
        _REVIEW_OLD,
    )
    order = await _waiting_order(flow.session, _ORDER_AT, stick_id=22)
    review_id = review.id
    order_id = order.id
    flow.session.expire_all()
    owner = _owner()
    opened = await _open_orders(flow, owner)
    before_open = len(flow.api.calls)
    await flow.click(
        owner,
        ReviewCB(action="open", item_id=review_id).pack(),
        _sent_text(owner, opened, flow.api),
    )
    opened_calls = flow.api.calls[before_open:]
    group = _of(opened_calls, SendMediaGroup)[-1]
    buttons = _of(opened_calls, SendMessage)[-1]
    anchor_id = _delivery_id(flow.api, buttons)
    frames = list(_REVIEW_ALBUMS[(OWNER_ID, anchor_id)])
    assert frames == _media_ids(flow.api, group)
    assert buttons.text == _ALBUM_BUTTONS
    card = _text_card(OWNER_ID, owner, buttons.text, anchor_id, buttons.reply_markup)
    assert await ReviewRepository(flow.session).moderate(review_id, "approved", ADMIN_ID) is not None
    flow.session.expire_all()
    before = len(flow.api.calls)

    await flow.click(owner, _back_button(buttons.reply_markup).callback_data, card)

    fresh = flow.api.calls[before:]
    kinds = [type(call) for call in fresh]
    assert kinds.index(AnswerCallbackQuery) < kinds.index(DeleteMessages)
    assert kinds.index(DeleteMessages) < kinds.index(EditMessageText)
    answers = _of(fresh, AnswerCallbackQuery)
    assert len(answers) == 1
    assert not answers[0].show_alert
    dropped = _of(fresh, DeleteMessages)
    assert len(dropped) == 1
    assert dropped[0].chat_id == OWNER_ID
    assert list(dropped[0].message_ids) == frames
    assert _of(fresh, DeleteMessage) == []
    assert _of(fresh, SendMessage) == []
    edits = _of(fresh, EditMessageText)
    assert len(edits) == 1
    assert edits[0].chat_id == OWNER_ID
    assert edits[0].message_id == anchor_id
    assert edits[0].text == "Заявок: 1. Старые сверху."
    views = await OrdersRepository(flow.session).waiting()
    assert _callbacks(edits[0].reply_markup) == _callbacks(orders_list_keyboard(views))
    assert _targets(edits[0].reply_markup) == [("shp", "uo_open", order_id)]
    assert _REVIEW_ALBUMS == {}
    stored = await ReviewRepository(flow.session).get_by_id(review_id)
    assert stored is not None
    assert stored.status == "approved"
