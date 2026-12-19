import asyncio
import html
import random
from datetime import datetime, timezone
from decimal import Decimal

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardMarkup,
    InputMediaPhoto,
    Message,
    ReplyKeyboardMarkup,
)
from sqlalchemy import delete, select, update
from sqlalchemy.orm import selectinload
from aiogram.utils.keyboard import InlineKeyboardBuilder

from db.shop_engine import shop_session_maker
from db.shop_models import (
    Customer,
    UsedOrder,
    UsedOrderNotice,
    UsedOrderStatus,
    UsedPhoto,
    UsedStick,
    UsedStickStatus,
)
from keyboards.callbacks import ShopCB
from keyboards.shop import used_admin_keyboard
from keyboards.used import used_photos_step_kb, used_preview_kb, used_saved_kb, used_text_step_kb
from keyboards.menu import (
    BTN_DECK_EXIT,
    BTN_DECK_NEXT,
    BTN_DECK_PREV,
    BTN_DECK_BACK,
    BTN_DECK_RESERVE,
    BTN_DECK_YES,
    BTN_GRIP_LEFT,
    BTN_GRIP_RIGHT,
    BTN_ACCESSORIES,
    BTN_GEAR,
    BTN_KIND_GOALIE,
    BTN_KIND_PLAYER,
    BTN_REPAIRED,
    BTN_STICKS,
    BTN_INCOME,
    BTN_ORDERS,
    BTN_SERVICE,
    BTN_USED_JOURNAL,
    SWITCH_TEXT,
    buyer_menu,
    menu_for,
    repaired_confirm_menu,
    repaired_deck_menu,
    repaired_grip_menu,
    repaired_kind_menu,
)
from repositories.orders import OrdersRepository, UsedClose
from repositories.used import UsedStickRepository
from services.order_code import order_code
from services.order_notices import NoticeUpdater, closed_stamp
from services.checkout import CheckoutText
from services.notify import StaffNotifier
from services.used_card import (
    ALBUM_LIMIT,
    DESCRIPTION_LIMIT,
    merge_photos,
    price_from_description,
    saved_card_text,
)
from states.used import UsedStickForm
from utils.access import IsStaff, Role, RoleResolver

router = Router()
_photo_lock = asyncio.Lock()
_ALBUM_WAIT = 0.8
_MENU_TEXTS = frozenset({BTN_STICKS, BTN_GEAR, BTN_ACCESSORIES, BTN_REPAIRED})
_staff = IsStaff()

KIND_PLAYER = "player"
KIND_GOALIE = "goalie"
GRIP_LEFT = "left"
GRIP_RIGHT = "right"
KIND_LABELS = {KIND_PLAYER: "Полевая", KIND_GOALIE: "Вратарская"}
GRIP_LABELS = {GRIP_LEFT: "Левый", GRIP_RIGHT: "Правый"}
_DESCRIPTION_TEMPLATE = (
    "Фирма:\n"
    "Загиб:\n"
    "Флекс:\n"
    "Длина:\n"
    "Город:\n"
    "Цена: 2500₽\n"
    "Зона ремонта:"
)
_GOALIE_DESCRIPTION_TEMPLATE = (
    "Фирма:\n"
    "Загиб:\n"
    "Длина гитары:\n"
    "Длина:\n"
    "Город:\n"
    "Цена: 4500₽\n"
    "Зона ремонта:"
)
_GOALIE_DEFAULT_PRICE = Decimal("4500")


def _description_template(kind: object) -> str:
    """Трафарет описания: у вратарской свои поля и цена 4500₽."""
    if kind == KIND_GOALIE:
        return _GOALIE_DESCRIPTION_TEMPLATE
    return _DESCRIPTION_TEMPLATE


def _choice_keyboard(pairs: list[tuple[str, str]]) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for action, title in pairs:
        builder.button(text=title, callback_data=ShopCB(action=action).pack())
    builder.adjust(2)
    return builder.as_markup()


def _card_text(data: dict, *, index: int, total: int) -> str:
    lines = [
        f"Б/у · {KIND_LABELS.get(str(data.get('kind')), '')}",
        f"Хват: {GRIP_LABELS.get(str(data.get('grip')), '')}",
        "",
        str(data.get("description") or ""),
    ]
    if total:
        lines.extend(["", f"Фото {index + 1} из {total}"])
    return "\n".join(lines)


async def begin_used(message: Message, state: FSMContext, *, edit: bool = True) -> None:
    await state.set_state(UsedStickForm.kind)
    text = "Б/у клюшка. Полевая или вратарская?"
    markup = _choice_keyboard(
        [("used_player", "Полевая"), ("used_goalie", "Вратарская")],
    )
    if not edit:
        await message.answer(text, reply_markup=markup)
        return
    try:
        await message.edit_text(text, reply_markup=markup)
    except TelegramBadRequest:
        await message.answer(text, reply_markup=markup)


@router.message(_staff, F.text == BTN_INCOME)
async def add_used(message: Message, state: FSMContext) -> None:
    await state.clear()
    await begin_used(message, state)


@router.callback_query(UsedStickForm.kind, ShopCB.filter(F.action.in_({"used_player", "used_goalie"})))
async def pick_kind(callback: CallbackQuery, callback_data: ShopCB, state: FSMContext) -> None:
    kind = KIND_PLAYER if callback_data.action == "used_player" else KIND_GOALIE
    await state.update_data(kind=kind)
    await state.set_state(UsedStickForm.grip)
    await callback.answer()
    if callback.message:
        await callback.message.edit_text(
            f"{KIND_LABELS[kind]}. Какой хват?",
            reply_markup=_choice_keyboard(
                [("used_left", "Левый"), ("used_right", "Правый")],
            ),
        )


@router.callback_query(UsedStickForm.grip, ShopCB.filter(F.action.in_({"used_left", "used_right"})))
async def pick_grip(callback: CallbackQuery, callback_data: ShopCB, state: FSMContext) -> None:
    grip = GRIP_LEFT if callback_data.action == "used_left" else GRIP_RIGHT
    await state.update_data(grip=grip)
    await state.set_state(UsedStickForm.description)
    await callback.answer()
    if callback.message:
        kind = (await state.get_data()).get("kind")
        await callback.message.edit_text(
            f"Хват: {GRIP_LABELS[grip]}.\n\nСкопируй трафарет, заполни и пришли сюда."
        )
        await callback.message.answer(
            "<pre>" + _description_template(kind) + "</pre>",
            parse_mode="HTML",
        )


@router.message(
    UsedStickForm.description,
    F.text,
    ~F.text.in_({BTN_INCOME, BTN_SERVICE, BTN_USED_JOURNAL, BTN_ORDERS}),
    ~F.text.in_(_MENU_TEXTS),
    ~F.text.startswith("/"),
)
async def take_description(message: Message, state: FSMContext) -> None:
    text = (message.text or "").strip()
    if not text:
        await message.answer("Напиши описание.")
        return
    if len(text) > DESCRIPTION_LIMIT:
        await message.answer(
            f"Слишком длинно. Нужно не больше {DESCRIPTION_LIMIT} символов."
        )
        return
    if (await state.get_data()).get("editing_text"):
        await state.update_data(description=text, editing_text=False)
        await _show_preview(message, state)
        return
    await state.update_data(description=text, photos=[])
    await state.set_state(UsedStickForm.photos)
    await message.answer(
        "Пришли фото, от одного до нескольких. Когда хватит, нажми Готово.",
        reply_markup=used_photos_step_kb(),
    )


def _photos_progress(count: int) -> str:
    return f"Фото {count} из {ALBUM_LIMIT}. Можно ещё или нажми «✅ Готово»."


@router.message(UsedStickForm.photos, F.photo)
async def take_photo(message: Message, state: FSMContext) -> None:
    """Один снимок отвечает сразу. На альбом отвечает только первый кадр, когда пачка уже собрана."""
    file_id = message.photo[-1].file_id
    group_id = message.media_group_id
    async with _photo_lock:
        data = await state.get_data()
        previous = list(data.get("photos") or [])
        photos = merge_photos(previous, [file_id])
        added = file_id in photos and file_id not in previous
        hit_limit = len(photos) >= ALBUM_LIMIT
        first_of_group = group_id is not None and data.get("photo_group") != group_id
        payload: dict = {"photos": photos}
        if first_of_group:
            payload["photo_group"] = group_id
        await state.update_data(**payload)
    if hit_limit and not added:
        if group_id is None or first_of_group:
            await message.answer("Уже 10 фото — это максимум. Нажми «✅ Готово».")
        return
    if group_id is None:
        await message.answer(_photos_progress(len(photos)), reply_markup=used_photos_step_kb())
        return
    if not first_of_group:
        return
    await asyncio.sleep(_ALBUM_WAIT)
    photos = list((await state.get_data()).get("photos") or [])
    await message.answer(_photos_progress(len(photos)), reply_markup=used_photos_step_kb())


async def _show_preview(message: Message, state: FSMContext) -> None:
    """Предпросмотр с первого фото. У прошлой карточки снимает кнопки и запоминает новую."""
    data = await state.get_data()
    photos = list(data.get("photos") or [])
    await state.update_data(photo_index=0)
    await state.set_state(UsedStickForm.preview)
    preview_id = data.get("preview_id")
    if preview_id is not None:
        try:
            await message.bot.edit_message_reply_markup(
                chat_id=message.chat.id,
                message_id=preview_id,
                reply_markup=None,
            )
        except TelegramBadRequest:
            pass
    text = _card_text(data, index=0, total=len(photos))
    markup = used_preview_kb(
        several=len(photos) > 1,
        can_add_photos=len(photos) < ALBUM_LIMIT,
    )
    try:
        sent = await message.answer_photo(photos[0], caption=text, reply_markup=markup)
    except TelegramBadRequest:
        sent = await message.answer(text, reply_markup=markup)
    await state.update_data(preview_id=sent.message_id)


@router.callback_query(UsedStickForm.photos, ShopCB.filter(F.action == "used_photos_done"))
async def preview_used(callback: CallbackQuery, state: FSMContext) -> None:
    data = await state.get_data()
    photos = list(data.get("photos") or [])
    if not photos:
        await callback.answer("Нужно хотя бы одно фото", show_alert=True)
        return
    await callback.answer()
    if isinstance(callback.message, Message):
        await _show_preview(callback.message, state)


@router.callback_query(UsedStickForm.preview, ShopCB.filter(F.action.in_({"used_prev", "used_next"})))
async def flip_preview(callback: CallbackQuery, callback_data: ShopCB, state: FSMContext) -> None:
    data = await state.get_data()
    photos = list(data.get("photos") or [])
    if len(photos) < 2 or callback.message is None:
        await callback.answer()
        return
    index = int(data.get("photo_index") or 0)
    index = (index + 1) % len(photos) if callback_data.action == "used_next" else (index - 1) % len(photos)
    await state.update_data(photo_index=index)
    await callback.answer()
    await callback.message.edit_media(
        InputMediaPhoto(
            media=photos[index],
            caption=_card_text(data, index=index, total=len(photos)),
        ),
        reply_markup=used_preview_kb(
            several=True,
            can_add_photos=len(photos) < ALBUM_LIMIT,
        ),
    )


@router.callback_query(UsedStickForm.preview, ShopCB.filter(F.action == "used_add_photos"))
async def used_add_photos(callback: CallbackQuery, state: FSMContext) -> None:
    """С предпросмотра снова на шаг фото. Уже загруженные снимки остаются."""
    data = await state.get_data()
    photos = list(data.get("photos") or [])
    if len(photos) >= ALBUM_LIMIT:
        await callback.answer("Уже 10 фото", show_alert=True)
        return
    await state.set_state(UsedStickForm.photos)
    await state.update_data(photo_group=None)
    await callback.answer()
    if isinstance(callback.message, Message):
        await callback.message.answer(
            f"Пришли ещё фото — можно добавить {ALBUM_LIMIT - len(photos)}. "
            "Когда хватит, нажми «✅ Готово».",
            reply_markup=used_photos_step_kb(),
        )


@router.callback_query(UsedStickForm.preview, ShopCB.filter(F.action == "used_edit_text"))
async def used_edit_text(callback: CallbackQuery, state: FSMContext) -> None:
    """Править текст карточки, не сбрасывая уже приложенные фото."""
    data = await state.get_data()
    description = str(data.get("description") or "")
    await state.set_state(UsedStickForm.description)
    await state.update_data(editing_text=True)
    await callback.answer()
    if not isinstance(callback.message, Message):
        return
    await callback.message.answer(
        "Пришли исправленный текст. Текущий — ниже: скопируй, поправь и отправь.",
        reply_markup=used_text_step_kb(),
    )
    await callback.message.answer(
        "<pre>" + html.escape(description) + "</pre>",
        parse_mode="HTML",
    )


@router.callback_query(UsedStickForm.description, ShopCB.filter(F.action == "used_to_preview"))
async def used_to_preview(callback: CallbackQuery, state: FSMContext) -> None:
    """Назад к предпросмотру без правок текста."""
    if not list((await state.get_data()).get("photos") or []):
        await callback.answer("Нужно хотя бы одно фото", show_alert=True)
        return
    await state.update_data(editing_text=False)
    await callback.answer()
    if isinstance(callback.message, Message):
        await _show_preview(callback.message, state)


@router.message(UsedStickForm.preview, F.photo)
async def preview_ignores_photo(message: Message) -> None:
    """Снимок на предпросмотре сам не дописывается: сначала кнопка на карточке."""
    await message.answer("Чтобы добавить фото, нажми «➕ Добавить ещё фото» на карточке.")


async def _close_preview(message: Message, text: str, *, append: bool) -> None:
    """Снимает кнопки предпросмотра: подпись, затем текст, затем только клавиатуру."""
    if append:
        current = message.caption or message.text or ""
        body = f"{current}\n\n{text}" if current else text
    else:
        body = text
    try:
        await message.edit_caption(caption=body, reply_markup=None)
    except TelegramBadRequest:
        try:
            await message.edit_text(body, reply_markup=None)
        except TelegramBadRequest:
            try:
                await message.edit_reply_markup(reply_markup=None)
            except TelegramBadRequest:
                pass


@router.callback_query(UsedStickForm.preview, ShopCB.filter(F.action == "used_ok"))
async def save_used(callback: CallbackQuery, state: FSMContext) -> None:
    data = await state.get_data()
    photos = list(data.get("photos") or [])
    kind = data.get("kind")
    grip = data.get("grip")
    description = data.get("description")
    if not photos or kind not in KIND_LABELS or grip not in GRIP_LABELS or not description:
        await callback.answer("Карточка не собрана", show_alert=True)
        return
    # Состояние снимаем до записи: повторный тап уже не попадёт в этот хендлер, данные ещё на месте.
    await state.set_state(None)
    index = int(data.get("photo_index") or 0) % len(photos)
    photos = [str(file_id) for file_id in photos[index:] + photos[:index]]
    description = str(description)
    price = price_from_description(description)
    if price is None and kind == KIND_GOALIE:
        price = _GOALIE_DEFAULT_PRICE
    async with shop_session_maker() as session:
        stick = await UsedStickRepository(session).create(
            kind=str(kind),
            grip=str(grip),
            description=description,
            photos=photos,
            created_by=callback.from_user.id if callback.from_user else None,
            price=price,
        )
        stick_id = stick.id
        await session.commit()
    await state.clear()
    await callback.answer("Сохранено")
    if callback.message:
        await _close_preview(
            callback.message,
            f"В колоде. Номер {order_code(stick_id)}.",
            append=True,
        )
        await callback.message.answer(
            saved_card_text(
                stick_id=stick_id,
                kind_label=KIND_LABELS[kind],
                grip_label=GRIP_LABELS[grip],
                description=description,
                price=price,
                photo_count=len(photos),
            ),
            reply_markup=used_saved_kb(),
        )


@router.callback_query(UsedStickForm.preview, ShopCB.filter(F.action == "used_no"))
async def cancel_used(callback: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await callback.answer()
    if callback.message:
        await _close_preview(callback.message, "Отменил. В колоду не клал.", append=False)
        await callback.message.answer(SWITCH_TEXT, reply_markup=await _reply_menu(callback.from_user))


@router.callback_query(ShopCB.filter(F.action == "used_more"))
async def used_more(callback: CallbackQuery, state: FSMContext) -> None:
    """Ещё одна б/у с карточки «сохранено». Новая форма — отдельным сообщением."""
    if not await _staff_user(callback):
        await callback.answer("Нет доступа", show_alert=True)
        return
    await state.clear()
    await callback.answer()
    if callback.message:
        try:
            await callback.message.edit_reply_markup(reply_markup=None)
        except TelegramBadRequest:
            pass
        await begin_used(callback.message, state, edit=False)


async def _swap_status(session, stick_id: int, old: str, new: str) -> bool:
    """Меняет статус, только если он всё ещё old. Из двух одновременных нажатий проходит одно."""
    result = await session.execute(
        update(UsedStick)
        .where(UsedStick.id == stick_id, UsedStick.status == old)
        .values(status=new)
    )
    return result.rowcount == 1


def _deck_caption(stick: UsedStick) -> str:
    grip = GRIP_LABELS.get(stick.grip, stick.grip)
    text = f"Клюшка {order_code(stick.id)}\nХват: {grip}\n\n{stick.description}"
    return text[:1024]


async def _delete_deck(bot, chat_id: int, data: dict) -> None:
    for message_id in list(data.get("album_ids") or []):
        try:
            await bot.delete_message(chat_id, int(message_id))
        except TelegramBadRequest:
            pass


async def _kind_has_sticks(kind: str) -> bool:
    async with shop_session_maker() as session:
        stick_id = await session.scalar(
            select(UsedStick.id)
            .join(UsedPhoto, UsedPhoto.stick_id == UsedStick.id)
            .where(
                UsedStick.status == UsedStickStatus.AVAILABLE,
                UsedStick.kind == kind,
            )
            .limit(1)
        )
    return stick_id is not None


async def _deck_ids(kind: str, grip: str) -> list[int]:
    async with shop_session_maker() as session:
        rows = (
            await session.scalars(
                select(UsedStick)
                .where(
                    UsedStick.status == UsedStickStatus.AVAILABLE,
                    UsedStick.kind == kind,
                    UsedStick.grip == grip,
                )
                .order_by(UsedStick.id)
                .options(selectinload(UsedStick.photos))
            )
        ).all()
        return [row.id for row in rows if row.photos]


async def _publish_deck(bot, chat_id: int, state: FSMContext) -> None:
    data = await state.get_data()
    stick_id = _current_stick_id(data)
    if stick_id is None:
        return
    await _delete_deck(bot, chat_id, data)
    async with shop_session_maker() as session:
        stick = await session.scalar(
            select(UsedStick)
            .where(UsedStick.id == stick_id)
            .options(selectinload(UsedStick.photos))
        )
    if stick is None or not stick.photos:
        return
    caption = _deck_caption(stick)
    photos = stick.photos[:10]
    try:
        if len(photos) == 1:
            sent = await bot.send_photo(chat_id, photos[0].file_id, caption=caption)
            album_ids = [sent.message_id]
        else:
            media = [
                InputMediaPhoto(media=photo.file_id, caption=caption if index == 0 else None)
                for index, photo in enumerate(photos)
            ]
            album = await bot.send_media_group(chat_id, media)
            album_ids = [item.message_id for item in album]
    except TelegramBadRequest:
        sent = await bot.send_message(chat_id, caption)
        album_ids = [sent.message_id]
    await state.update_data(album_ids=album_ids)


async def _show_deck_card(message: Message, state: FSMContext) -> None:
    await _publish_deck(message.bot, message.chat.id, state)


@router.message(F.text == BTN_REPAIRED)
async def open_repaired(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    await _delete_deck(message.bot, message.chat.id, data)
    await state.set_data({"deck_stage": "kind"})
    await message.answer("Ремонтные. Полевая или вратарская?", reply_markup=repaired_kind_menu())


@router.message(F.text.in_({BTN_KIND_PLAYER, BTN_KIND_GOALIE}))
async def deck_kind(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    if data.get("deck_stage") != "kind":
        return
    kind = KIND_PLAYER if message.text == BTN_KIND_PLAYER else KIND_GOALIE
    if not await _kind_has_sticks(kind):
        await state.set_data({})
        await message.answer("Пока нет таких клюшек.", reply_markup=buyer_menu())
        return
    await state.update_data(deck_stage="grip", deck_kind=kind)
    await message.answer(f"{KIND_LABELS[kind]}. Какой хват?", reply_markup=repaired_grip_menu())


@router.message(F.text.in_({BTN_GRIP_LEFT, BTN_GRIP_RIGHT}))
async def deck_grip(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    if data.get("deck_stage") != "grip":
        return
    kind = data.get("deck_kind")
    if kind not in KIND_LABELS:
        return
    grip = GRIP_LEFT if message.text == BTN_GRIP_LEFT else GRIP_RIGHT
    stick_ids = await _deck_ids(str(kind), grip)
    if not stick_ids:
        await state.set_data({})
        await message.answer("Пока нет таких клюшек.", reply_markup=buyer_menu())
        return
    random.shuffle(stick_ids)
    await state.update_data(deck_stage="deck", deck_ids=stick_ids, deck_pos=0, album_ids=[])
    await message.answer(SWITCH_TEXT, reply_markup=repaired_deck_menu())
    await _show_deck_card(message, state)


def _current_stick_id(data: dict) -> int | None:
    ids = [int(item) for item in list(data.get("deck_ids") or [])]
    if not ids:
        return None
    pos = int(data.get("deck_pos") or 0)
    if pos < 0 or pos >= len(ids):
        return None
    return ids[pos]


async def _drop_press(message: Message) -> None:
    try:
        await message.delete()
    except TelegramBadRequest:
        pass


@router.message(F.text.in_({BTN_DECK_PREV, BTN_DECK_NEXT}))
async def shift_deck(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    if data.get("deck_stage") != "deck":
        return
    await _drop_press(message)
    ids = [int(item) for item in list(data.get("deck_ids") or [])]
    pos = int(data.get("deck_pos") or 0)
    if not ids:
        return
    if message.text == BTN_DECK_PREV:
        if pos <= 0:
            await message.answer("Это начало.")
            return
        pos -= 1
    elif len(ids) < 2:
        await message.answer("Это единственная.")
        return
    elif pos >= len(ids) - 1:
        await message.answer("Это конец колоды.")
        return
    else:
        pos += 1
    await state.update_data(deck_pos=pos)
    await _show_deck_card(message, state)


def _buyer_lines(user) -> tuple[str, str]:
    buyer = user.full_name if user is not None and user.full_name else "Покупатель"
    nick = f"@{user.username}" if user is not None and user.username else "не указан"
    return buyer, nick


def _used_order_text(stick: UsedStick, buyer: str, nick: str) -> str:
    kind = KIND_LABELS.get(stick.kind, stick.kind)
    grip = GRIP_LABELS.get(stick.grip, stick.grip).lower()
    description = stick.description.strip()
    lines = [f"Клюшка {order_code(stick.id)}", "", f"{kind} · {grip} хват"]
    if description:
        lines.extend(["", description])
    lines.extend(["", f"Покупатель: {buyer}", f"Ник: {nick}"])
    return "\n".join(lines)


def _client_lines(stick: UsedStick) -> list[str]:
    grip = GRIP_LABELS.get(stick.grip, stick.grip)
    lines = [f"Клюшка {order_code(stick.id)}", f"Хват: {grip}"]
    description = stick.description.strip()
    if description:
        lines.append(description)
    return lines


async def _send_client_card(
    message: Message, stick: UsedStick, code: str, reply_markup=None
) -> bool:
    caption = CheckoutText.accepted_caption(_client_lines(stick), code)
    photos = stick.photos[:10]
    if not photos:
        await message.answer(caption, reply_markup=reply_markup, parse_mode="HTML")
        return True
    if len(photos) == 1:
        try:
            await message.answer_photo(
                photos[0].file_id,
                caption=caption,
                parse_mode="HTML",
                reply_markup=reply_markup,
            )
        except TelegramBadRequest:
            await message.answer(caption, reply_markup=reply_markup, parse_mode="HTML")
        return True
    media = [
        InputMediaPhoto(
            media=photo.file_id,
            caption=caption if index == 0 else None,
            parse_mode="HTML" if index == 0 else None,
        )
        for index, photo in enumerate(photos)
    ]
    try:
        await message.answer_media_group(media)
    except TelegramBadRequest:
        await message.answer(caption, reply_markup=reply_markup, parse_mode="HTML")
        return True
    return False


async def _used_customer(session, user) -> Customer:
    customer = await session.scalar(select(Customer).where(Customer.telegram_id == user.id))
    if customer is not None:
        customer.name = user.full_name or customer.name
        customer.username = user.username
        return customer
    customer = Customer(
        telegram_id=user.id,
        name=user.full_name or "Покупатель",
        username=user.username,
    )
    session.add(customer)
    await session.flush()
    return customer


async def _remember_notice(
    stick_id: int,
    order_id: int,
    chat_id: int,
    message_id: int,
    kind: str,
    body: str,
) -> None:
    async with shop_session_maker() as session:
        session.add(
            UsedOrderNotice(
                stick_id=stick_id,
                order_id=order_id,
                chat_id=chat_id,
                message_id=message_id,
                kind=kind,
                body=body[:1024],
            )
        )
        await session.commit()


async def _send_order(
    bot,
    chat_id,
    stick_id: int,
    order_id: int,
    order: str,
    file_ids: list[str],
    title: str = "Новая бронь",
    back: bool = False,
) -> None:
    card = f"{title}\n\n{order}"[:1024]
    buttons = used_admin_keyboard(order_id, back=back)
    if len(file_ids) > 1:
        media = [
            InputMediaPhoto(media=file_id, caption=card if index == 0 else None)
            for index, file_id in enumerate(file_ids[:10])
        ]
        try:
            await bot.send_media_group(chat_id, media)
        except TelegramBadRequest:
            sent = await bot.send_message(chat_id, card, reply_markup=buttons)
            await _remember_notice(stick_id, order_id, chat_id, sent.message_id, "text", card)
            return
        sent = await bot.send_message(chat_id, "Продажа или отмена.", reply_markup=buttons)
        await _remember_notice(
            stick_id, order_id, chat_id, sent.message_id, "text", "Продажа или отмена."
        )
        return
    if file_ids:
        try:
            sent = await bot.send_photo(chat_id, file_ids[0], caption=card, reply_markup=buttons)
        except TelegramBadRequest:
            sent = await bot.send_message(chat_id, card, reply_markup=buttons)
            await _remember_notice(stick_id, order_id, chat_id, sent.message_id, "text", card)
            return
        await _remember_notice(stick_id, order_id, chat_id, sent.message_id, "photo", card)
        return
    sent = await bot.send_message(chat_id, card, reply_markup=buttons)
    await _remember_notice(stick_id, order_id, chat_id, sent.message_id, "text", card)


async def _notify_used_admins(
    bot, stick_id: int, order_id: int, order: str, file_ids: list[str]
) -> None:
    """Карточка брони владельцам и админам. Кто не нажал /start — пропускается."""
    card = f"Новая бронь\n\n{order}"[:1024]
    buttons = used_admin_keyboard(order_id)
    async with shop_session_maker() as session:
        delivered = await StaffNotifier(bot, session).send(card, buttons, file_ids)
    # У альбома кнопки на отдельном сообщении, в карточке его текст и правят при закрытии.
    body = "Продажа или отмена." if len(file_ids) > 1 else card
    for chat_id, message_id, kind in delivered:
        await _remember_notice(stick_id, order_id, chat_id, message_id, kind, body)


@router.message(F.text == BTN_DECK_RESERVE)
async def deck_reserve_ask(message: Message, state: FSMContext) -> None:
    if (await state.get_data()).get("deck_stage") != "deck":
        return
    await state.update_data(deck_stage="confirm")
    await message.answer("Подтвердить эту клюшку?", reply_markup=repaired_confirm_menu())


@router.message(F.text == BTN_DECK_BACK)
async def deck_reserve_back(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    if data.get("deck_stage") != "confirm":
        return
    ids = [int(item) for item in list(data.get("deck_ids") or [])]
    pos = int(data.get("deck_pos") or 0)
    if ids and pos < len(ids) - 1:
        pos += 1
    await state.update_data(deck_stage="deck", deck_pos=pos)
    await message.answer(SWITCH_TEXT, reply_markup=repaired_deck_menu())
    await _show_deck_card(message, state)


@router.message(F.text == BTN_DECK_YES)
async def deck_reserve_yes(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    if data.get("deck_stage") != "confirm" or message.from_user is None:
        return
    stick_id = _current_stick_id(data)
    if stick_id is None:
        return
    buyer, nick = _buyer_lines(message.from_user)
    async with shop_session_maker() as session:
        stick = await session.scalar(
            select(UsedStick)
            .where(UsedStick.id == stick_id)
            .options(selectinload(UsedStick.photos))
        )
        if stick is None or not await _swap_status(
            session, stick.id, UsedStickStatus.AVAILABLE, UsedStickStatus.RESERVED
        ):
            await state.update_data(deck_stage="deck")
            await message.answer("Эта клюшка уже забронирована.", reply_markup=repaired_deck_menu())
            await _show_deck_card(message, state)
            return
        customer = await _used_customer(session, message.from_user)
        used_order = UsedOrder(
            stick_id=stick.id,
            customer_id=customer.id,
            status=UsedOrderStatus.WAITING,
        )
        session.add(used_order)
        await session.flush()
        order_id = used_order.id
        order = _used_order_text(stick, buyer, nick)
        file_ids = [photo.file_id for photo in stick.photos]
        stick_id = stick.id
        await session.commit()
        session.expunge(stick)
    await _notify_used_admins(message.bot, stick_id, order_id, order, file_ids)
    await _delete_deck(message.bot, message.chat.id, data)
    placed = await _send_client_card(
        message, stick, order_code(stick.id), reply_markup=buyer_menu()
    )
    await message.answer(
        CheckoutText.template(f"{order_code(stick.id)} · Клюшка"),
        parse_mode="HTML",
    )
    await state.set_data({})
    if not placed:
        await message.answer(SWITCH_TEXT, reply_markup=buyer_menu())


@router.message(F.text == BTN_DECK_EXIT, StateFilter("*"))
async def deck_exit(message: Message, state: FSMContext) -> None:
    """«Выйти» из колоды и со старой кнопки после рестарта.

    MemoryStorage пуст, deck_stage нет, а кнопка ещё на экране телефона —
    всё равно меню покупателя. Раньше такое нажатие проглатывалось.
    """
    data = await state.get_data()
    if data.get("deck_stage") in {"kind", "grip", "deck", "confirm"}:
        await _delete_deck(message.bot, message.chat.id, data)
    await state.clear()
    await message.answer(SWITCH_TEXT, reply_markup=buyer_menu())


async def _staff_user(event: Message | CallbackQuery) -> bool:
    """Списание и заявки: владелец или админ. Сессия закрывается до записи в базу."""
    async with shop_session_maker() as session:
        return await _staff(event, session)


async def _role_allows(user_id: int | None) -> bool:
    """Журнал б/у и закрытие заявок: владелец или админ из таблицы."""
    if user_id is None:
        return False
    async with shop_session_maker() as session:
        role = await RoleResolver.role_of(session, user_id)
    return role in {Role.OWNER, Role.ADMIN}


async def _reply_menu(user) -> ReplyKeyboardMarkup:
    """Меню по роли. Владелец после б/у сохраняет «Кабинет»."""
    if user is None:
        return menu_for(Role.BUYER)
    async with shop_session_maker() as session:
        role = await RoleResolver.role_of(session, user.id)
    return menu_for(role)


def _journal_label(stick_id: int, kind: str, grip: str, *, sale: bool) -> str:
    title = "Продажа" if sale else "Добавил"
    return (
        f"{title} · {KIND_LABELS.get(kind, kind)} · "
        f"{GRIP_LABELS.get(grip, grip)} · {order_code(stick_id)}"
    )


def _journal_keyboard(rows: list[tuple[int, str, str, str]]) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for stick_id, kind, grip, status in rows:
        builder.button(
            text=_journal_label(stick_id, kind, grip, sale=False),
            callback_data=ShopCB(action="uj_add", item_id=stick_id).pack(),
        )
        if status == UsedStickStatus.SOLD:
            builder.button(
                text=_journal_label(stick_id, kind, grip, sale=True),
                callback_data=ShopCB(action="uj_sale", item_id=stick_id).pack(),
            )
    builder.adjust(1)
    return builder.as_markup()


def _journal_card_keyboard(*, sale: bool, stick_id: int) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    action = "uj_unsell" if sale else "uj_del"
    builder.button(text="Назад", callback_data=ShopCB(action="uj_back").pack())
    builder.button(text="Удалить", callback_data=ShopCB(action=action, item_id=stick_id).pack())
    builder.adjust(2)
    return builder.as_markup()


async def _recent_used() -> list[tuple[int, str, str, str]]:
    async with shop_session_maker() as session:
        rows = (
            await session.execute(
                select(UsedStick.id, UsedStick.kind, UsedStick.grip, UsedStick.status)
                .order_by(UsedStick.id.desc())
                .limit(20)
            )
        ).all()
        return [(row.id, row.kind, row.grip, row.status) for row in rows]


async def _apply_used_close(
    callback: CallbackQuery, session, order_id: int, *, sold: bool
) -> UsedClose | None:
    """Закрывает waiting-заявку. Сессию не коммитит. None — уже закрыто."""
    user = callback.from_user
    if user is None:
        return None
    closed = await OrdersRepository(session).close_used(order_id, sold=sold, closed_by=user.id)
    if closed.already_closed or closed.closed_at is None:
        return None
    return closed


@router.callback_query(ShopCB.filter(F.action.in_({"used_sale", "used_cancel"})))
async def close_used(callback: CallbackQuery, callback_data: ShopCB) -> None:
    """Старые карточки: в кнопке номер клюшки, заявку ищем по нему."""
    user = callback.from_user
    if user is None or not await _role_allows(user.id):
        await callback.answer("Только админ", show_alert=True)
        return
    sold = callback_data.action == "used_sale"
    async with shop_session_maker() as session:
        order_id = await session.scalar(
            select(UsedOrder.id)
            .where(
                UsedOrder.stick_id == callback_data.item_id,
                UsedOrder.status == UsedOrderStatus.WAITING,
            )
            .order_by(UsedOrder.id.desc())
            .limit(1)
        )
        closed = (
            await _apply_used_close(callback, session, order_id, sold=sold)
            if order_id is not None
            else None
        )
        if closed is None or closed.closed_at is None:
            await callback.answer("Бронь уже закрыта", show_alert=True)
            return
        actor_name = (user.full_name or "").strip() or str(user.id)
        stamp = closed_stamp(sold, actor_name, closed.closed_at)
        # До правок карточек: SQLite иначе держит запись на время сети.
        await session.commit()
        await NoticeUpdater(callback.bot).close(closed.notices, stamp)
    await callback.answer("Подтвердил" if sold else "Отменил")


@router.callback_query(ShopCB.filter(F.action.in_({"uo_sale", "uo_cancel"})))
async def close_order(callback: CallbackQuery, callback_data: ShopCB) -> None:
    """Новые карточки: в кнопке номер заявки."""
    user = callback.from_user
    if user is None or not await _role_allows(user.id):
        await callback.answer("Только админ", show_alert=True)
        return
    sold = callback_data.action == "uo_sale"
    async with shop_session_maker() as session:
        closed = await _apply_used_close(callback, session, callback_data.item_id, sold=sold)
        if closed is None or closed.closed_at is None:
            await callback.answer("Бронь уже закрыта", show_alert=True)
            return
        actor_name = (user.full_name or "").strip() or str(user.id)
        stamp = closed_stamp(sold, actor_name, closed.closed_at)
        # До правок карточек: SQLite иначе держит запись на время сети.
        await session.commit()
        await NoticeUpdater(callback.bot).close(closed.notices, stamp)
    await callback.answer("Подтвердил" if sold else "Отменил")


def _age(created_at: datetime) -> str:
    if created_at.tzinfo is None:
        created_at = created_at.replace(tzinfo=timezone.utc)
    minutes = max(0, int((datetime.now(timezone.utc) - created_at).total_seconds() // 60))
    if minutes < 60:
        return f"{minutes} мин"
    if minutes < 60 * 24:
        return f"{minutes // 60} ч"
    return f"{minutes // (60 * 24)} д"


@router.callback_query(ShopCB.filter(F.action == "uo_open"))
async def open_order_card(callback: CallbackQuery, callback_data: ShopCB) -> None:
    if not await _staff_user(callback):
        await callback.answer("Нет доступа", show_alert=True)
        return
    message = callback.message
    async with shop_session_maker() as session:
        order = await session.get(UsedOrder, callback_data.item_id)
        stick = None
        if order is not None and order.status == UsedOrderStatus.WAITING:
            stick = await session.scalar(
                select(UsedStick)
                .where(UsedStick.id == order.stick_id, UsedStick.status == UsedStickStatus.RESERVED)
                .options(selectinload(UsedStick.photos))
            )
        customer = await session.get(Customer, order.customer_id) if stick and order.customer_id else None
    if order is None or stick is None:
        await callback.answer("Бронь уже закрыта", show_alert=True)
        return
    await callback.answer()
    if customer is not None:
        buyer = customer.name
        nick = f"@{customer.username}" if customer.username else "не указан"
    else:
        buyer, nick = "неизвестен", "не указан"
    if message is not None:
        try:
            await message.delete()
        except TelegramBadRequest:
            pass
    await _send_order(
        callback.bot,
        callback.from_user.id,
        stick.id,
        order.id,
        _used_order_text(stick, buyer, nick),
        [photo.file_id for photo in stick.photos],
        title=f"Заявка · ждёт {_age(order.created_at)}",
        back=True,
    )


@router.message(F.text == BTN_USED_JOURNAL)
async def open_used_journal_menu(message: Message, state: FSMContext) -> None:
    user = message.from_user
    if not await _role_allows(user.id if user else None):
        await message.answer("Нет доступа.", reply_markup=buyer_menu())
        return
    await state.clear()
    sticks = await _recent_used()
    text = "Журнал б/у." if sticks else "Журнал б/у пуст."
    await message.answer(text, reply_markup=_journal_keyboard(sticks))


@router.callback_query(ShopCB.filter(F.action == "uj"))
async def open_used_journal(callback: CallbackQuery) -> None:
    if not await _role_allows(callback.from_user.id if callback.from_user else None):
        await callback.answer("Нет доступа", show_alert=True)
        return
    sticks = await _recent_used()
    text = "Журнал б/у." if sticks else "Журнал б/у пуст."
    await callback.answer()
    if callback.message:
        await callback.message.edit_text(text, reply_markup=_journal_keyboard(sticks))


async def _send_journal_card(callback: CallbackQuery, stick: UsedStick, *, sale: bool) -> None:
    caption = _deck_caption(stick)
    if sale:
        caption = f"Продажа\n\n{caption}"
    markup = _journal_card_keyboard(sale=sale, stick_id=stick.id)
    if callback.message is None:
        return
    if stick.photos:
        try:
            await callback.message.answer_photo(
                stick.photos[0].file_id, caption=caption, reply_markup=markup
            )
        except TelegramBadRequest:
            await callback.message.answer(caption, reply_markup=markup)
        return
    await callback.message.answer(caption, reply_markup=markup)


@router.callback_query(ShopCB.filter(F.action == "uj_add"))
async def open_added(callback: CallbackQuery, callback_data: ShopCB) -> None:
    if not await _role_allows(callback.from_user.id if callback.from_user else None):
        await callback.answer("Нет доступа", show_alert=True)
        return
    async with shop_session_maker() as session:
        stick = await session.scalar(
            select(UsedStick)
            .where(UsedStick.id == callback_data.item_id)
            .options(selectinload(UsedStick.photos))
        )
        if stick is None:
            await callback.answer("Запись не найдена", show_alert=True)
            return
        await callback.answer()
        await _send_journal_card(callback, stick, sale=False)


@router.callback_query(ShopCB.filter(F.action == "uj_sale"))
async def open_sale(callback: CallbackQuery, callback_data: ShopCB) -> None:
    if not await _role_allows(callback.from_user.id if callback.from_user else None):
        await callback.answer("Нет доступа", show_alert=True)
        return
    async with shop_session_maker() as session:
        stick = await session.scalar(
            select(UsedStick)
            .where(UsedStick.id == callback_data.item_id)
            .options(selectinload(UsedStick.photos))
        )
        if stick is None or stick.status != UsedStickStatus.SOLD:
            await callback.answer("Продажи нет", show_alert=True)
            return
        await callback.answer()
        await _send_journal_card(callback, stick, sale=True)


@router.callback_query(ShopCB.filter(F.action == "uj_back"))
async def journal_back(callback: CallbackQuery) -> None:
    await callback.answer()
    if callback.message:
        try:
            await callback.message.delete()
        except TelegramBadRequest:
            pass


@router.callback_query(ShopCB.filter(F.action == "uj_del"))
async def delete_added(callback: CallbackQuery, callback_data: ShopCB) -> None:
    if not await _role_allows(callback.from_user.id if callback.from_user else None):
        await callback.answer("Нет доступа", show_alert=True)
        return
    async with shop_session_maker() as session:
        stick = await session.get(UsedStick, callback_data.item_id)
        if stick is None:
            await callback.answer("Запись не найдена", show_alert=True)
            return
        if stick.status == UsedStickStatus.SOLD:
            await callback.answer("Сначала отмени продажу", show_alert=True)
            return
        if stick.status == UsedStickStatus.RESERVED:
            await callback.answer("Сначала сними бронь", show_alert=True)
            return
        await session.execute(delete(UsedOrderNotice).where(UsedOrderNotice.stick_id == stick.id))
        await session.execute(delete(UsedOrder).where(UsedOrder.stick_id == stick.id))
        await session.execute(delete(UsedPhoto).where(UsedPhoto.stick_id == stick.id))
        await session.delete(stick)
        await session.commit()
    await callback.answer("Удалил")
    if callback.message:
        try:
            await callback.message.delete()
        except TelegramBadRequest:
            pass


@router.callback_query(ShopCB.filter(F.action == "uj_unsell"))
async def undo_sale(callback: CallbackQuery, callback_data: ShopCB) -> None:
    user = callback.from_user
    if not await _role_allows(user.id if user else None):
        await callback.answer("Нет доступа", show_alert=True)
        return
    async with shop_session_maker() as session:
        if not await _swap_status(
            session, callback_data.item_id, UsedStickStatus.SOLD, UsedStickStatus.AVAILABLE
        ):
            await callback.answer("Продажи нет", show_alert=True)
            return
        order = await session.scalar(
            select(UsedOrder)
            .where(
                UsedOrder.stick_id == callback_data.item_id,
                UsedOrder.status == UsedOrderStatus.SOLD,
            )
            .order_by(UsedOrder.id.desc())
            .limit(1)
        )
        notices = None
        if order is not None:
            order.status = UsedOrderStatus.RETURNED
            order.closed_at = datetime.now(timezone.utc)
            order.closed_by = user.id if user else None
            notices = (
                await session.scalars(
                    select(UsedOrderNotice).where(UsedOrderNotice.order_id == order.id)
                )
            ).all()
        # До правок карточек: SQLite иначе держит запись на время сети.
        await session.commit()
        if notices is not None:
            await NoticeUpdater(callback.bot).close(
                notices,
                "✅ Заказ подтвержден\n↩️ Продажа отменена, клюшка в колоде",
            )
    await callback.answer("Вернул в колоду")
    if callback.message:
        try:
            await callback.message.delete()
        except TelegramBadRequest:
            pass
