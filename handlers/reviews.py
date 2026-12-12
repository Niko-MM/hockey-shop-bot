"""Отзывы покупателя: карусель опубликованных, форма нового отзыва и модерация.

Карусель повторяет витрину: одно фото — подпись и кнопки на нём, два и больше —
альбом, текст с кнопками следующим сообщением. Id кадров альбома лежат в FSM
под ключом album и стираются при листании, чтобы старые снимки не копились.

Карточка на модерацию уходит владельцу и админам. Куда она встала, помнит
moderation_notices: у объекта те же поля, что NoticeUpdater читает у заявки
(chat_id, message_id, kind, body, with_buttons). Отдельной таблицы под отзывы
в схеме нет. После рестарта список пуст — штамп тогда ставится на нажатое
сообщение, как повторная правка карточки заявки.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, InputMediaPhoto, Message, User
from sqlalchemy.ext.asyncio import AsyncSession

from config import settings
from keyboards.menu import (
    BTN_ACCESSORIES,
    BTN_ADD_USED,
    BTN_CABINET,
    BTN_DECK_BACK,
    BTN_DECK_EXIT,
    BTN_DECK_NEXT,
    BTN_DECK_PREV,
    BTN_DECK_RESERVE,
    BTN_DECK_YES,
    BTN_GEAR,
    BTN_GRIP_LEFT,
    BTN_GRIP_RIGHT,
    BTN_KIND_GOALIE,
    BTN_KIND_PLAYER,
    BTN_ORDERS,
    BTN_REPAIRED,
    BTN_REVIEWS,
    BTN_SALE,
    BTN_SERVICE,
    BTN_STICKS,
    BTN_STOCK,
    BTN_USED_JOURNAL,
    SWITCH_TEXT,
    buyer_menu,
)
from keyboards.reviews import (
    ReviewCB,
    format_moderation_review,
    format_public_review,
    review_confirm_kb,
    review_moderation_kb,
    review_rating_kb,
    review_step_cancel_kb,
    reviews_carousel_kb,
)
from repositories.reviews import ReviewRepository
from services.notify import StaffNotifier
from services.order_notices import NoticeUpdater
from utils.access import IsStaff

router = Router()

# Подпись к фото — не длиннее 1024, в альбоме — не больше 10. Как у StaffNotifier.
_CAPTION_LIMIT = 1024
_MESSAGE_LIMIT = 4096
_ALBUM_LIMIT = 10
# Шапка карточки в худшем случае оставляет под текст около 800 символов,
# иначе подпись к одному фото не влезет в лимит Telegram.
_TEXT_LIMIT = 800
# Кадры альбома приходят пачкой. Текст спрашиваем один раз, когда пачка уже собрана.
_ALBUM_WAIT = 0.8
# У альбома нет клавиатуры. Короткая строка с кнопками — то, что правит NoticeUpdater,
# как «Продажа или отмена.» у заявки. Текст отзыва при этом остаётся подписью альбома.
_ALBUM_BUTTONS = "Опубликовать или отклонить."

_EMPTY = "Опубликованных отзывов пока нет."
_ASK_RATING = "Оцени от 1 до 5."
_ASK_PHOTOS = "Пришли фото отзыва: от 1 до 10 штук. Можно одним снимком или альбомом."
_NEED_PHOTO = "Без фото отзыв не отправить. Пришли хотя бы одно фото."
_ASK_TEXT = f"Напиши текст отзыва, до {_TEXT_LIMIT} символов."
_TEXT_LONG = f"Слишком длинный текст. Нужно не больше {_TEXT_LIMIT} символов."
_NEED_TEXT = "Напиши текст отзыва."
_PENDING = "У тебя уже есть отзыв на модерации."
_THANKS = "Спасибо! Отзыв отправлен на проверку."
_RESTART = "Собери отзыв заново: открой «Отзывы»."
_RATING_BUTTON = "Выбери оценку кнопкой."
_CONFIRM_HINT = "Проверь отзыв и нажми «Отправить на публикацию»."
_ALREADY = "Отзыв уже обработан"
_PUBLISHED = "Отзыв опубликован"
_DECLINED = "Отзыв отклонён"
_AUTHOR_PUBLISHED = "🎉 Ваш отзыв опубликован и уже появился в разделе «⭐ Отзывы»!"
_AUTHOR_REJECTED = "К сожалению, ваш отзыв не прошёл модерацию."

# Кнопки меню не считаем текстом отзыва: их забирают свои хендлеры.
_MENU_TEXTS = frozenset(
    {
        BTN_SALE,
        BTN_ADD_USED,
        BTN_CABINET,
        BTN_STOCK,
        BTN_SERVICE,
        BTN_USED_JOURNAL,
        BTN_ORDERS,
        BTN_STICKS,
        BTN_GEAR,
        BTN_ACCESSORIES,
        BTN_REPAIRED,
        BTN_REVIEWS,
        BTN_KIND_PLAYER,
        BTN_KIND_GOALIE,
        BTN_GRIP_LEFT,
        BTN_GRIP_RIGHT,
        BTN_DECK_EXIT,
        BTN_DECK_RESERVE,
        BTN_DECK_YES,
        BTN_DECK_BACK,
        BTN_DECK_PREV,
        BTN_DECK_NEXT,
    }
)

_album_lock = asyncio.Lock()
# review_id → карточки, которые уже лежат у персонала. Живут, пока запущен процесс.
_NOTICES: dict[int, list[ModerationNotice]] = {}


class ReviewForm(StatesGroup):
    """Оценка, фото, текст, подтверждение."""

    rating = State()
    photos = State()
    text = State()
    confirm = State()


class ModerationNotice:
    """Куда ушла карточка отзыва. NoticeUpdater.close читает эти поля как у заявки."""

    def __init__(self, chat_id: int, message_id: int, kind: str, body: str) -> None:
        self.chat_id = chat_id
        self.message_id = message_id
        self.kind = kind
        self.body = body
        # Кнопки на этом сообщении есть: при штампе их снимают.
        self.with_buttons = True


def moderation_notices(review_id: int) -> list[ModerationNotice]:
    """Карточки этого отзыва. Шаг модерации отдаёт их в NoticeUpdater.close."""
    return list(_NOTICES.get(review_id, ()))


def _remember_notice(review_id: int, chat_id: int, message_id: int, kind: str, body: str) -> None:
    _NOTICES.setdefault(review_id, []).append(
        ModerationNotice(chat_id, message_id, kind, body)
    )


def _author_name(user: User) -> str:
    name = (user.first_name or "").strip()
    if not name:
        return "Покупатель"
    return name[:128]


def _actor_name(user: User) -> str:
    """Имя в штампе, как у заявки: full_name, а если его нет — telegram id."""
    return (user.full_name or "").strip() or str(user.id)


def _shop_time(value: datetime) -> datetime:
    """Наивное время из базы — UTC. На штампе — settings.tz."""
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(settings.tz)


def _moderation_stamp(action: str, actor_name: str, moment: datetime) -> str:
    """«✅ Опубликовано — Иван, 11.12 14:05» или «❌ Отклонено — …»."""
    mark = "✅ Опубликовано" if action == "approved" else "❌ Отклонено"
    return f"{mark} — {actor_name}, {_shop_time(moment).strftime('%d.%m %H:%M')}"


async def _stamp_pressed(message: object, stamp: str) -> None:
    """Отметка на нажатой карточке. Повтор той же правки из NoticeUpdater — не ошибка."""
    if not isinstance(message, Message):
        return
    photo = bool(message.photo)
    current = (message.caption if photo else message.text) or ""
    text = f"{current}\n\n{stamp}"
    try:
        if photo:
            await message.edit_caption(caption=text, reply_markup=None)
        else:
            await message.edit_text(text, reply_markup=None)
    except TelegramBadRequest:
        return


async def _drop_buttons(message: object) -> None:
    """Снимает клавиатуру, если на нажатом сообщении она ещё висит."""
    if not isinstance(message, Message) or message.reply_markup is None:
        return
    try:
        await message.edit_reply_markup(reply_markup=None)
    except (TelegramBadRequest, TelegramForbiddenError):
        return


def _message_text(text: str) -> str:
    if len(text) <= _MESSAGE_LIMIT:
        return text
    return text[: _MESSAGE_LIMIT - 1].rstrip() + "…"


def _album_ids(data: dict) -> list[int]:
    raw = data.get("album") or []
    if not isinstance(raw, (list, tuple)):
        return []
    return [item for item in raw if isinstance(item, int)]


def _photo_ids(data: dict) -> list[str]:
    raw = data.get("photo_file_ids") or []
    if not isinstance(raw, (list, tuple)):
        return []
    return [item for item in raw if isinstance(item, str) and item][:_ALBUM_LIMIT]


def _form_payload(data: dict) -> tuple[int, list[str], str] | None:
    rating = data.get("rating")
    text = data.get("text")
    photos = _photo_ids(data)
    if not isinstance(rating, int) or not 1 <= rating <= 5:
        return None
    if not isinstance(text, str):
        return None
    body = text.strip()
    if not body or len(body) > _TEXT_LIMIT or not photos:
        return None
    return rating, photos, body


def _chat_id(event: Message | CallbackQuery) -> int | None:
    if isinstance(event, Message):
        return event.chat.id
    message = event.message
    chat = getattr(message, "chat", None)
    chat_id = getattr(chat, "id", None)
    if isinstance(chat_id, int):
        return chat_id
    user = event.from_user
    if user is not None:
        return user.id
    return None


async def _delete_album(bot: Bot, chat_id: int | None, data: dict) -> None:
    """Стирает кадры прошлого альбома. Ошибка Telegram не мешает новому показу."""
    ids = _album_ids(data)
    if not ids or not isinstance(chat_id, int):
        return
    try:
        await bot.delete_messages(chat_id, ids)
    except TelegramBadRequest:
        for message_id in ids:
            try:
                await bot.delete_message(chat_id, message_id)
            except TelegramBadRequest:
                pass


async def _close_inline(message: object) -> None:
    """Удаляет инлайн-сообщение. Если Telegram не даёт удалить — снимает кнопки."""
    if not isinstance(message, Message):
        return
    try:
        await message.delete()
    except TelegramBadRequest:
        try:
            await message.edit_reply_markup(reply_markup=None)
        except TelegramBadRequest:
            return


async def _buyer_menu(bot: Bot, chat_id: int | None) -> None:
    if not isinstance(chat_id, int):
        return
    try:
        await bot.send_message(chat_id, SWITCH_TEXT, reply_markup=buyer_menu())
    except TelegramBadRequest:
        return


async def _publish(
    message: Message,
    text: str,
    markup: InlineKeyboardMarkup,
    file_ids: list[str],
) -> list[int]:
    """Новая карточка. Возвращает id кадров, которые надо стереть при листании.

    Одно фото, и текст влезает в подпись — кнопки на фото, как карточка витрины.
    Иначе альбом (или одиночный снимок без подписи) и текст с кнопками следом:
    у альбома нет своей клавиатуры. Битый file_id не роняет экран — остаётся текст.
    """
    body = _message_text(text)
    if len(file_ids) >= 2:
        try:
            sent = await message.bot.send_media_group(
                message.chat.id,
                [InputMediaPhoto(media=file_id) for file_id in file_ids],
            )
        except TelegramBadRequest:
            await message.answer(body, reply_markup=markup, parse_mode="HTML")
            return []
        await message.answer(body, reply_markup=markup, parse_mode="HTML")
        return [item.message_id for item in sent]
    if len(file_ids) == 1 and len(text) <= _CAPTION_LIMIT:
        try:
            await message.answer_photo(
                file_ids[0],
                caption=text,
                reply_markup=markup,
                parse_mode="HTML",
            )
        except TelegramBadRequest:
            await message.answer(body, reply_markup=markup, parse_mode="HTML")
        return []
    album: list[int] = []
    if len(file_ids) == 1:
        try:
            sent = await message.answer_photo(file_ids[0])
            album = [sent.message_id]
        except TelegramBadRequest:
            album = []
    await message.answer(body, reply_markup=markup, parse_mode="HTML")
    return album


def _shown_photo_ids(message: Message) -> list[str]:
    photos = message.photo or []
    return [photo.file_id for photo in photos if photo.file_id]


async def _show_single(
    message: Message,
    text: str,
    markup: InlineKeyboardMarkup,
    photo: str | None,
) -> None:
    """Одно сообщение: правка подписи, замена кадра или текст без фото.

    Сюда попадает только короткая подпись или карточка без снимка.
    Длинный текст и альбом публикует _publish отдельными сообщениями.
    """
    current = _shown_photo_ids(message)
    if photo:
        try:
            if not current:
                await _close_inline(message)
                await message.answer_photo(
                    photo,
                    caption=text,
                    reply_markup=markup,
                    parse_mode="HTML",
                )
            elif photo in current:
                await message.edit_caption(caption=text, reply_markup=markup, parse_mode="HTML")
            else:
                await message.edit_media(
                    InputMediaPhoto(media=photo, caption=text, parse_mode="HTML"),
                    reply_markup=markup,
                )
            return
        except TelegramBadRequest as exc:
            if "message is not modified" in str(exc).lower():
                return
            await _close_inline(message)
            try:
                await message.answer_photo(
                    photo,
                    caption=text,
                    reply_markup=markup,
                    parse_mode="HTML",
                )
            except TelegramBadRequest:
                await message.answer(_message_text(text), reply_markup=markup, parse_mode="HTML")
            return
    if current:
        await _close_inline(message)
        await message.answer(_message_text(text), reply_markup=markup, parse_mode="HTML")
        return
    try:
        await message.edit_text(_message_text(text), reply_markup=markup, parse_mode="HTML")
    except TelegramBadRequest as exc:
        if "message is not modified" not in str(exc).lower():
            raise


async def _show_card(
    target: Message | CallbackQuery,
    state: FSMContext,
    text: str,
    markup: InlineKeyboardMarkup,
    photos: list[str],
) -> None:
    """Первый экран — новые сообщения. Листание правит карточку и стирает старый альбом."""
    file_ids = photos[:_ALBUM_LIMIT]
    if isinstance(target, Message):
        data = await state.get_data()
        await _delete_album(target.bot, target.chat.id, data)
        album = await _publish(target, text, markup, file_ids)
        await state.update_data(album=album)
        return
    message = target.message
    if not isinstance(message, Message):
        return
    data = await state.get_data()
    previous = _album_ids(data)
    short_photo = len(file_ids) == 1 and len(text) <= _CAPTION_LIMIT
    if short_photo or not file_ids:
        await _delete_album(message.bot, message.chat.id, data)
        await state.update_data(album=[])
        await _show_single(message, text, markup, file_ids[0] if short_photo else None)
        return
    await _delete_album(message.bot, message.chat.id, {"album": previous})
    await _close_inline(message)
    album = await _publish(message, text, markup, file_ids)
    await state.update_data(album=album)


async def _show_page(
    target: Message | CallbackQuery,
    state: FSMContext,
    session: AsyncSession,
    page: int,
    total: int | None = None,
) -> None:
    repo = ReviewRepository(session)
    if total is None:
        total = await repo.count_approved()
    if total <= 0:
        await _show_card(target, state, _EMPTY, reviews_carousel_kb(0, 0), [])
        await state.update_data(review_page=0, review_total=0)
        return
    if page < 0:
        page = 0
    elif page >= total:
        page = total - 1
    review = await repo.get_approved_by_offset(page)
    if review is None:
        await _show_card(target, state, _EMPTY, reviews_carousel_kb(0, 0), [])
        await state.update_data(review_page=0, review_total=0)
        return
    photos = [photo.file_id for photo in review.photos][:_ALBUM_LIMIT]
    await _show_card(
        target,
        state,
        format_public_review(review),
        reviews_carousel_kb(page, total),
        photos,
    )
    await state.update_data(review_page=page, review_total=total)


async def _send_moderation(
    bot: Bot,
    chat_id: int,
    text: str,
    markup: InlineKeyboardMarkup,
    file_ids: list[str],
) -> tuple[int, str, str]:
    """Одному получателю. Возвращает сообщение, которое правит NoticeUpdater.

    Одно фото и карточка влезает в подпись — kind photo, body равна подписи.
    Альбом — kind text: кнопки висят на следующем сообщении, альбом их не держит.
    Если карточка длиннее подписи, на сообщении с кнопками весь текст.
    Битый file_id — тому же чату уходит текст, как в StaffNotifier.
    """
    ids = file_ids[:_ALBUM_LIMIT]
    if len(ids) > 1:
        return await _send_album(bot, chat_id, text, markup, ids)
    if len(ids) == 1:
        return await _send_single_photo(bot, chat_id, text, markup, ids[0])
    sent_text = _message_text(text)
    sent = await bot.send_message(chat_id, sent_text, reply_markup=markup, parse_mode="HTML")
    return sent.message_id, "text", sent_text


async def _send_single_photo(
    bot: Bot,
    chat_id: int,
    text: str,
    markup: InlineKeyboardMarkup,
    file_id: str,
) -> tuple[int, str, str]:
    if len(text) <= _CAPTION_LIMIT:
        try:
            sent = await bot.send_photo(
                chat_id,
                file_id,
                caption=text,
                reply_markup=markup,
                parse_mode="HTML",
            )
        except TelegramBadRequest:
            sent_text = _message_text(text)
            sent = await bot.send_message(
                chat_id, sent_text, reply_markup=markup, parse_mode="HTML"
            )
            return sent.message_id, "text", sent_text
        return sent.message_id, "photo", text
    try:
        await bot.send_photo(chat_id, file_id)
    except TelegramBadRequest:
        pass
    sent_text = _message_text(text)
    sent = await bot.send_message(chat_id, sent_text, reply_markup=markup, parse_mode="HTML")
    return sent.message_id, "text", sent_text


async def _send_album(
    bot: Bot,
    chat_id: int,
    text: str,
    markup: InlineKeyboardMarkup,
    file_ids: list[str],
) -> tuple[int, str, str]:
    caption = text[:_CAPTION_LIMIT]
    media = [
        InputMediaPhoto(
            media=file_id,
            caption=caption if index == 0 else None,
            parse_mode="HTML" if index == 0 else None,
        )
        for index, file_id in enumerate(file_ids)
    ]
    try:
        await bot.send_media_group(chat_id, media)
    except TelegramBadRequest:
        sent_text = _message_text(text)
        sent = await bot.send_message(chat_id, sent_text, reply_markup=markup, parse_mode="HTML")
        return sent.message_id, "text", sent_text
    if len(text) <= _CAPTION_LIMIT:
        sent = await bot.send_message(chat_id, _ALBUM_BUTTONS, reply_markup=markup)
        return sent.message_id, "text", _ALBUM_BUTTONS
    sent_text = _message_text(text)
    sent = await bot.send_message(chat_id, sent_text, reply_markup=markup, parse_mode="HTML")
    return sent.message_id, "text", sent_text


async def _notify_staff(
    bot: Bot,
    session: AsyncSession,
    review,
    username: str | None,
) -> None:
    """Та же рассылка, что у заявки: владельцы из настроек, затем админы.

    Кто не нажал /start — TelegramForbiddenError, его пропускаем.
    В список для NoticeUpdater попадает только доставленное сообщение с кнопками.
    """
    text = format_moderation_review(review, username=username)
    markup = review_moderation_kb(review.id)
    file_ids = [photo.file_id for photo in review.photos][:_ALBUM_LIMIT]
    for chat_id in await StaffNotifier(bot, session).recipients():
        try:
            message_id, kind, body = await _send_moderation(bot, chat_id, text, markup, file_ids)
        except TelegramForbiddenError:
            continue
        _remember_notice(review.id, chat_id, message_id, kind, body)


async def _ask_review_text(message: Message, state: FSMContext) -> None:
    photos = _photo_ids(await state.get_data())
    if not photos:
        await message.answer(_NEED_PHOTO, reply_markup=review_step_cancel_kb())
        return
    await state.set_state(ReviewForm.text)
    await message.answer(_ASK_TEXT, reply_markup=review_step_cancel_kb())


async def _still_collecting(state: FSMContext, group_id: str) -> bool:
    if await state.get_state() != ReviewForm.photos.state:
        return False
    data = await state.get_data()
    return data.get("group_id") == group_id


async def _remind_photo(
    message: Message,
    state: FSMContext,
    text: str,
    markup: InlineKeyboardMarkup,
) -> None:
    """Один ответ на альбом. Хвост уже принятой пачки молчит."""
    data = await state.get_data()
    group_id = message.media_group_id
    if group_id and group_id in {data.get("group_id"), data.get("reminded_group")}:
        return
    if group_id:
        await state.update_data(reminded_group=group_id)
    await message.answer(text, reply_markup=markup)


@router.callback_query(ReviewCB.filter(F.action == "home"), StateFilter("*"))
async def review_home(callback: CallbackQuery, state: FSMContext) -> None:
    """Выход в меню покупателя из карусели и с любого шага формы."""
    data = await state.get_data()
    chat_id = _chat_id(callback)
    await callback.answer()
    if chat_id is not None:
        await _delete_album(callback.bot, chat_id, data)
    await state.clear()
    await _close_inline(callback.message)
    await _buyer_menu(callback.bot, chat_id)


@router.callback_query(ReviewCB.filter(F.action == "noop"))
async def review_noop(callback: CallbackQuery) -> None:
    await callback.answer()


@router.callback_query(ReviewCB.filter(F.action.in_({"page", "prev", "next"})))
async def review_page(
    callback: CallbackQuery,
    callback_data: ReviewCB,
    state: FSMContext,
    session: AsyncSession,
) -> None:
    """item_id — номер отзыва с нуля. Стрелки клавиатуры уже несут этот номер."""
    data = await state.get_data()
    total = await ReviewRepository(session).count_approved()
    page = callback_data.item_id
    if page < 0:
        page = 0
    elif total > 0 and page >= total:
        page = total - 1
    if page == data.get("review_page") and total == data.get("review_total"):
        await callback.answer()
        return
    await callback.answer()
    await _show_page(callback, state, session, page, total)


@router.message(F.text == BTN_REVIEWS)
async def open_reviews(message: Message, state: FSMContext, session: AsyncSession) -> None:
    data = await state.get_data()
    await _delete_album(message.bot, message.chat.id, data)
    await state.clear()
    await _show_page(message, state, session, 0)


@router.callback_query(ReviewCB.filter(F.action.in_({"write", "create"})))
async def review_write(
    callback: CallbackQuery,
    state: FSMContext,
    session: AsyncSession,
) -> None:
    """«Оставить отзыв». Клавиатура шлёт write, create оставлен на тот же вход."""
    user = callback.from_user
    if user is None:
        await callback.answer()
        return
    if await ReviewRepository(session).has_pending(user.id):
        await callback.answer(_PENDING, show_alert=True)
        return
    data = await state.get_data()
    chat_id = _chat_id(callback)
    await callback.answer()
    if chat_id is not None:
        await _delete_album(callback.bot, chat_id, data)
    await _close_inline(callback.message)
    await state.set_state(ReviewForm.rating)
    await state.set_data({})
    if chat_id is not None:
        await callback.bot.send_message(chat_id, _ASK_RATING, reply_markup=review_rating_kb())


@router.callback_query(ReviewForm.rating, ReviewCB.filter(F.action == "rate"))
async def pick_rating(
    callback: CallbackQuery,
    callback_data: ReviewCB,
    state: FSMContext,
) -> None:
    if not 1 <= callback_data.item_id <= 5:
        await callback.answer()
        return
    await state.update_data(rating=callback_data.item_id, photo_file_ids=[], group_id=None)
    await state.set_state(ReviewForm.photos)
    await callback.answer()
    message = callback.message
    if isinstance(message, Message):
        try:
            await message.edit_text(_ASK_PHOTOS, reply_markup=review_step_cancel_kb())
        except TelegramBadRequest:
            await message.answer(_ASK_PHOTOS, reply_markup=review_step_cancel_kb())
        return
    chat_id = _chat_id(callback)
    if chat_id is not None:
        await callback.bot.send_message(chat_id, _ASK_PHOTOS, reply_markup=review_step_cancel_kb())


@router.message(ReviewForm.rating, F.text, ~F.text.in_(_MENU_TEXTS), ~F.text.startswith("/"))
async def rating_needs_button(message: Message) -> None:
    await message.answer(_RATING_BUTTON, reply_markup=review_rating_kb())


@router.message(ReviewForm.photos, F.photo)
async def take_review_photo(message: Message, state: FSMContext) -> None:
    """Один снимок уходит в текст сразу. Альбом копится и спрашивает текст один раз."""
    photo = message.photo[-1]
    file_id = photo.file_id
    group_id = message.media_group_id
    if group_id is None:
        await state.update_data(photo_file_ids=[file_id], group_id=None)
        await _ask_review_text(message, state)
        return
    async with _album_lock:
        data = await state.get_data()
        seen = data.get("group_id") == group_id
        photos: list[str] = _photo_ids(data) if seen else []
        if file_id not in photos and len(photos) < _ALBUM_LIMIT:
            photos.append(file_id)
        await state.update_data(photo_file_ids=photos, group_id=group_id)
    if seen:
        return
    await asyncio.sleep(_ALBUM_WAIT)
    if not await _still_collecting(state, group_id):
        return
    await _ask_review_text(message, state)


@router.message(ReviewForm.photos, F.text, ~F.text.in_(_MENU_TEXTS), ~F.text.startswith("/"))
async def photos_need_picture(message: Message) -> None:
    await message.answer(_NEED_PHOTO, reply_markup=review_step_cancel_kb())


@router.message(ReviewForm.text, F.text, ~F.text.in_(_MENU_TEXTS), ~F.text.startswith("/"))
async def take_review_text(message: Message, state: FSMContext) -> None:
    raw = (message.text or "").strip()
    if not raw:
        await message.answer(_NEED_TEXT, reply_markup=review_step_cancel_kb())
        return
    if len(raw) > _TEXT_LIMIT:
        await message.answer(_TEXT_LONG, reply_markup=review_step_cancel_kb())
        return
    user = message.from_user
    data = await state.get_data()
    rating = data.get("rating")
    photos = _photo_ids(data)
    if user is None or not isinstance(rating, int) or not photos:
        await state.clear()
        await message.answer(_RESTART, reply_markup=buyer_menu())
        return
    await state.update_data(text=raw)
    # Состояние подтверждения — до превью. Кнопка «Отправить» может прийти,
    # пока Telegram ещё принимает сообщение с карточкой: изоляции событий нет.
    await state.set_state(ReviewForm.confirm)
    preview = SimpleNamespace(
        rating=rating,
        author_name=_author_name(user),
        text=raw,
        created_at=datetime.now(timezone.utc),
    )
    await _show_card(message, state, format_public_review(preview), review_confirm_kb(), photos)


@router.message(ReviewForm.text, F.photo)
async def text_needs_words(message: Message, state: FSMContext) -> None:
    """Хвост альбома приходит уже после вопроса про текст — второй раз не спрашиваем."""
    await _remind_photo(message, state, _NEED_TEXT, review_step_cancel_kb())


@router.callback_query(ReviewForm.confirm, ReviewCB.filter(F.action == "send"))
async def send_review(
    callback: CallbackQuery,
    state: FSMContext,
    session: AsyncSession,
) -> None:
    user = callback.from_user
    data = await state.get_data()
    payload = _form_payload(data)
    if user is None or payload is None:
        await callback.answer(_RESTART, show_alert=True)
        chat_id = _chat_id(callback)
        if chat_id is not None:
            await _delete_album(callback.bot, chat_id, data)
        await state.clear()
        await _close_inline(callback.message)
        await _buyer_menu(callback.bot, chat_id)
        return
    if await ReviewRepository(session).has_pending(user.id):
        await callback.answer(_PENDING, show_alert=True)
        return
    rating, photos, text = payload
    review = await ReviewRepository(session).create_review(
        user_id=user.id,
        author_name=_author_name(user),
        rating=rating,
        text=text,
        photo_file_ids=photos,
    )
    # До рассылки: ошибка Telegram иначе откатит pending, и персонал его не увидит.
    await session.commit()
    await callback.answer()
    await _notify_staff(callback.bot, session, review, user.username)
    chat_id = _chat_id(callback)
    if chat_id is not None:
        await _delete_album(callback.bot, chat_id, data)
    await state.clear()
    await _close_inline(callback.message)
    if chat_id is None:
        return
    try:
        await callback.bot.send_message(chat_id, _THANKS, reply_markup=buyer_menu())
    except TelegramBadRequest:
        return


@router.message(ReviewForm.confirm, F.text, ~F.text.in_(_MENU_TEXTS), ~F.text.startswith("/"))
async def confirm_needs_button(message: Message) -> None:
    await message.answer(_CONFIRM_HINT, reply_markup=review_confirm_kb())


@router.message(ReviewForm.confirm, F.photo)
async def confirm_ignores_photo(message: Message, state: FSMContext) -> None:
    await _remind_photo(message, state, _CONFIRM_HINT, review_confirm_kb())


@router.callback_query(ReviewCB.filter(F.action.in_({"approved", "rejected"})), IsStaff())
async def moderate_review(
    callback: CallbackQuery,
    callback_data: ReviewCB,
    session: AsyncSession,
) -> None:
    """Публикация или отказ. Повторный клик не меняет уже закрытый отзыв."""
    user = callback.from_user
    if user is None:
        return
    repo = ReviewRepository(session)
    review = await repo.moderate(
        review_id=callback_data.item_id,
        status=callback_data.action,
        moderator_id=user.id,
    )
    if review is None:
        await callback.answer(_ALREADY, show_alert=True)
        await _drop_buttons(callback.message)
        return
    moment = review.moderated_at or datetime.now(timezone.utc)
    stamp = _moderation_stamp(callback_data.action, _actor_name(user), moment)
    review_id = review.id
    author_id = review.user_id
    # До штампа и сообщения автору. Ошибка Telegram откатывает незакоммиченный
    # статус, а параллельное открытие «⭐ Отзывы» его ещё не видит.
    await session.commit()
    await NoticeUpdater(callback.bot).close(moderation_notices(review_id), stamp)
    # Карточки из памяти уже закрыты. Нажатое сообщение могло туда не попасть
    # после рестарта — тогда штамп ставится здесь. Повтор той же правки не ошибка.
    await _stamp_pressed(callback.message, stamp)
    author_text = _AUTHOR_PUBLISHED if callback_data.action == "approved" else _AUTHOR_REJECTED
    try:
        await callback.bot.send_message(author_id, author_text)
    except (TelegramForbiddenError, TelegramBadRequest):
        pass
    await callback.answer(_PUBLISHED if callback_data.action == "approved" else _DECLINED)
