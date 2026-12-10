import html
import random
from datetime import datetime, timezone
from decimal import Decimal

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, InputMediaPhoto, Message
from sqlalchemy import delete, select, update
from sqlalchemy.orm import selectinload
from aiogram.utils.keyboard import InlineKeyboardBuilder

from config import settings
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
from keyboards.menu import (
    BTN_DECK_EXIT,
    BTN_DECK_NEXT,
    BTN_DECK_PREV,
    BTN_DECK_BACK,
    BTN_DECK_RESERVE,
    BTN_DECK_YES,
    BTN_GRIP_LEFT,
    BTN_GRIP_RIGHT,
    BTN_KIND_GOALIE,
    BTN_KIND_PLAYER,
    BTN_REPAIRED,
    BTN_INCOME,
    BTN_ORDERS,
    BTN_SERVICE,
    BTN_USED_JOURNAL,
    SWITCH_TEXT,
    buyer_menu,
    main_menu,
    repaired_confirm_menu,
    repaired_deck_menu,
    repaired_grip_menu,
    repaired_kind_menu,
)
from keyboards.service import service_menu
from services.notify import StaffNotifier
from states.used import UsedStickForm, UsedWriteoff
from utils.access import IsStaff, Role, RoleResolver

router = Router()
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


def _choice_keyboard(pairs: list[tuple[str, str]]) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for action, title in pairs:
        builder.button(text=title, callback_data=ShopCB(action=action).pack())
    builder.adjust(2)
    return builder.as_markup()


def _preview_keyboard(*, several: bool) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    if several:
        builder.button(text="‹ Фото", callback_data=ShopCB(action="used_prev").pack())
        builder.button(text="Фото ›", callback_data=ShopCB(action="used_next").pack())
    builder.button(text="Подтвердить", callback_data=ShopCB(action="used_ok").pack())
    builder.button(text="Отмена", callback_data=ShopCB(action="used_no").pack())
    builder.adjust(2, 2) if several else builder.adjust(2)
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


async def begin_used(message: Message, state: FSMContext) -> None:
    await state.set_state(UsedStickForm.kind)
    text = "Б/у клюшка. Полевая или вратарская?"
    markup = _choice_keyboard(
        [("used_player", "Полевая"), ("used_goalie", "Вратарская")],
    )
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
        await callback.message.edit_text(
            f"Хват: {GRIP_LABELS[grip]}.\n\nСкопируй трафарет, заполни и пришли сюда."
        )
        await callback.message.answer("<pre>" + _DESCRIPTION_TEMPLATE + "</pre>", parse_mode="HTML")


@router.message(
    UsedStickForm.description,
    F.text,
    ~F.text.in_({BTN_INCOME, BTN_SERVICE, BTN_USED_JOURNAL, BTN_ORDERS}),
    ~F.text.startswith("/"),
)
async def take_description(message: Message, state: FSMContext) -> None:
    text = (message.text or "").strip()
    if not text:
        await message.answer("Напиши описание.")
        return
    await state.update_data(description=text, photos=[])
    await state.set_state(UsedStickForm.photos)
    await message.answer(
        "Пришли фото, от одного до нескольких. Когда хватит, нажми Готово.",
        reply_markup=_choice_keyboard([("used_photos_done", "Готово")]),
    )


@router.message(UsedStickForm.photos, F.photo)
async def take_photo(message: Message, state: FSMContext) -> None:
    photo = message.photo[-1]
    data = await state.get_data()
    photos = list(data.get("photos") or [])
    photos.append(photo.file_id)
    await state.update_data(photos=photos)
    await message.answer(f"Фото {len(photos)}. Можно ещё или нажми Готово.")


@router.callback_query(UsedStickForm.photos, ShopCB.filter(F.action == "used_photos_done"))
async def preview_used(callback: CallbackQuery, state: FSMContext) -> None:
    data = await state.get_data()
    photos = list(data.get("photos") or [])
    if not photos:
        await callback.answer("Нужно хотя бы одно фото", show_alert=True)
        return
    await state.update_data(photo_index=0)
    await state.set_state(UsedStickForm.preview)
    await callback.answer()
    if callback.message:
        await callback.message.answer_photo(
            photos[0],
            caption=_card_text(data, index=0, total=len(photos)),
            reply_markup=_preview_keyboard(several=len(photos) > 1),
        )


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
        reply_markup=_preview_keyboard(several=True),
    )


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
    index = int(data.get("photo_index") or 0) % len(photos)
    photos = photos[index:] + photos[:index]
    async with shop_session_maker() as session:
        stick = UsedStick(
            kind=str(kind),
            grip=str(grip),
            price=Decimal("0"),
            description=str(description),
            status=UsedStickStatus.AVAILABLE,
        )
        session.add(stick)
        await session.flush()
        for position, file_id in enumerate(photos):
            session.add(UsedPhoto(stick_id=stick.id, file_id=str(file_id), position=position))
        await session.commit()
        stick_id = stick.id
    await state.clear()
    await callback.answer()
    if callback.message:
        await callback.message.edit_caption(
            caption=f"{callback.message.caption}\n\nВ колоде. Номер {stick_code(stick_id)}.",
            reply_markup=None,
        )
        await callback.message.answer("Сохранил.", reply_markup=main_menu())


@router.callback_query(UsedStickForm.preview, ShopCB.filter(F.action == "used_no"))
async def cancel_used(callback: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await callback.answer()
    if callback.message:
        await callback.message.edit_caption(caption="Отменил. В колоду не клал.", reply_markup=None)
        await callback.message.answer(SWITCH_TEXT, reply_markup=main_menu())


def stick_code(stick_id: int) -> str:
    return f"{stick_id:04d}"


async def _swap_status(session, stick_id: int, old: str, new: str) -> bool:
    """Меняет статус, только если он всё ещё old. Из двух одновременных нажатий проходит одно."""
    result = await session.execute(
        update(UsedStick)
        .where(UsedStick.id == stick_id, UsedStick.status == old)
        .values(status=new)
    )
    return result.rowcount == 1


async def _close_order(session, stick_id: int, old: str, new: str, user_id: int | None) -> int | None:
    """Закрывает последнюю заявку клюшки в статусе old. Возвращает её id или None."""
    order = await session.scalar(
        select(UsedOrder)
        .where(UsedOrder.stick_id == stick_id, UsedOrder.status == old)
        .order_by(UsedOrder.id.desc())
        .limit(1)
    )
    if order is None:
        return None
    order.status = new
    order.closed_at = datetime.now(timezone.utc)
    order.closed_by = user_id
    return order.id


def _deck_caption(stick: UsedStick) -> str:
    grip = GRIP_LABELS.get(stick.grip, stick.grip)
    text = f"Клюшка {stick_code(stick.id)}\nХват: {grip}\n\n{stick.description}"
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
    lines = [f"Клюшка {stick_code(stick.id)}", "", f"{kind} · {grip} хват"]
    if description:
        lines.extend(["", description])
    lines.extend(["", f"Покупатель: {buyer}", f"Ник: {nick}"])
    return "\n".join(lines)


def _admin_contact() -> str:
    nick = settings.seller_chat.strip().lstrip("@")
    return f"@{nick}" if nick else "админу"


def _client_caption(stick: UsedStick) -> str:
    grip = html.escape(GRIP_LABELS.get(stick.grip, stick.grip))
    contact = html.escape(_admin_contact())
    instruction = "\n".join(
        [
            "👇 <b>Как оформить заказ:</b>",
            "1. Скопируйте шаблон из следующего сообщения.",
            f"2. Заполните свои данные и отправьте менеджеру: {contact}",
        ]
    )
    head = [f"Клюшка {stick_code(stick.id)}", f"Хват: {grip}"]
    description = html.escape(stick.description.strip())
    room = 1024 - len(instruction) - 2
    body = "\n".join(head)
    if description and room > len(body) + 2:
        body = f"{body}\n\n{description[: room - len(body) - 2].rstrip()}"
    return f"{body}\n\n{instruction}"


def _client_template(stick: UsedStick) -> str:
    text = "\n".join(
        [
            f"Заказ: Клюшка #{stick_code(stick.id)}",
            "Способ доставки (СДЭК / Почта России):",
            "Адрес отделения:",
            "ФИО получателя:",
            "Телефон:",
        ]
    )
    return f"<pre>{html.escape(text)}</pre>"


async def _send_client_card(message: Message, stick: UsedStick, reply_markup=None) -> bool:
    caption = _client_caption(stick)
    photos = stick.photos[:10]
    if not photos:
        await message.answer(caption, reply_markup=reply_markup, parse_mode="HTML")
        return True
    if len(photos) == 1:
        await message.answer_photo(
            photos[0].file_id,
            caption=caption,
            parse_mode="HTML",
            reply_markup=reply_markup,
        )
        return True
    media = [
        InputMediaPhoto(
            media=photo.file_id,
            caption=caption if index == 0 else None,
            parse_mode="HTML" if index == 0 else None,
        )
        for index, photo in enumerate(photos)
    ]
    await message.answer_media_group(media)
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
) -> None:
    card = f"{title}\n\n{order}"[:1024]
    buttons = used_admin_keyboard(order_id)
    if len(file_ids) > 1:
        media = [
            InputMediaPhoto(media=file_id, caption=card if index == 0 else None)
            for index, file_id in enumerate(file_ids[:10])
        ]
        await bot.send_media_group(chat_id, media)
        sent = await bot.send_message(chat_id, "Продажа или отмена.", reply_markup=buttons)
        await _remember_notice(
            stick_id, order_id, chat_id, sent.message_id, "text", "Продажа или отмена."
        )
        return
    if file_ids:
        sent = await bot.send_photo(chat_id, file_ids[0], caption=card, reply_markup=buttons)
        await _remember_notice(stick_id, order_id, chat_id, sent.message_id, "photo", card)
        return
    sent = await bot.send_message(chat_id, card, reply_markup=buttons)
    await _remember_notice(stick_id, order_id, chat_id, sent.message_id, "text", card)


async def _mark_order_notices(bot, mark: str, *, order_id: int | None, stick_id: int) -> None:
    """Без order_id трогает только старые карточки клюшки, не привязанные к заявке."""
    if order_id is not None:
        where = UsedOrderNotice.order_id == order_id
    else:
        where = (UsedOrderNotice.stick_id == stick_id) & UsedOrderNotice.order_id.is_(None)
    async with shop_session_maker() as session:
        notices = (await session.scalars(select(UsedOrderNotice).where(where))).all()
    for notice in notices:
        text = f"{notice.body}\n\n{mark}"[:1024]
        try:
            if notice.kind == "photo":
                await bot.edit_message_caption(
                    chat_id=notice.chat_id,
                    message_id=notice.message_id,
                    caption=text,
                    reply_markup=None,
                )
            else:
                await bot.edit_message_text(
                    text,
                    chat_id=notice.chat_id,
                    message_id=notice.message_id,
                    reply_markup=None,
                )
        except TelegramBadRequest:
            continue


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
    placed = await _send_client_card(message, stick, reply_markup=buyer_menu())
    await message.answer(_client_template(stick), parse_mode="HTML")
    await state.set_data({})
    if not placed:
        await message.answer(SWITCH_TEXT, reply_markup=buyer_menu())


@router.message(F.text == BTN_DECK_EXIT)
async def deck_exit(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    if data.get("deck_stage") not in {"kind", "grip", "deck", "confirm"}:
        return
    await _delete_deck(message.bot, message.chat.id, data)
    await state.set_data({})
    await message.answer(SWITCH_TEXT, reply_markup=buyer_menu())


def _writeoff_keyboard(stick_id: int) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="Списать", callback_data=ShopCB(action="woff_yes", item_id=stick_id).pack())
    builder.button(text="Отмена", callback_data=ShopCB(action="woff_no").pack())
    builder.adjust(2)
    return builder.as_markup()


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


@router.callback_query(ShopCB.filter(F.action == "woff"))
async def ask_used_writeoff(callback: CallbackQuery, state: FSMContext) -> None:
    if not await _staff_user(callback):
        await callback.answer("Нет доступа", show_alert=True)
        return
    await state.set_state(UsedWriteoff.number)
    await callback.answer()
    if callback.message:
        await callback.message.edit_text("Номер б/у клюшки, например 0001.")


@router.message(
    UsedWriteoff.number,
    F.text,
    ~F.text.in_({BTN_INCOME, BTN_SERVICE, BTN_USED_JOURNAL, BTN_ORDERS}),
    ~F.text.startswith("/"),
)
async def take_writeoff_number(message: Message, state: FSMContext) -> None:
    if not await _staff_user(message):
        await state.clear()
        await message.answer("Нет доступа.", reply_markup=buyer_menu())
        return
    raw = (message.text or "").strip()
    if not raw.isdigit():
        await message.answer("Номер как 0001.")
        return
    stick_id = int(raw)
    async with shop_session_maker() as session:
        stick = await session.scalar(
            select(UsedStick)
            .where(UsedStick.id == stick_id)
            .options(selectinload(UsedStick.photos))
        )
        if stick is None:
            await message.answer("Такого номера нет.")
            return
        if stick.status == UsedStickStatus.RESERVED:
            await message.answer(f"Клюшка {stick_code(stick.id)} в брони. Сначала отмени бронь.")
            return
        if stick.status != UsedStickStatus.AVAILABLE:
            await message.answer(f"Клюшка {stick_code(stick.id)} уже не в колоде.")
            return
        session.expunge(stick)
    await state.clear()
    caption = _deck_caption(stick)
    markup = _writeoff_keyboard(stick.id)
    if stick.photos:
        await message.answer_photo(stick.photos[0].file_id, caption=caption, reply_markup=markup)
        return
    await message.answer(caption, reply_markup=markup)


@router.callback_query(ShopCB.filter(F.action == "woff_yes"))
async def confirm_used_writeoff(callback: CallbackQuery, callback_data: ShopCB) -> None:
    if not await _staff_user(callback):
        await callback.answer("Нет доступа", show_alert=True)
        return
    async with shop_session_maker() as session:
        stick = await session.get(UsedStick, callback_data.item_id)
        if stick is None:
            await callback.answer("Такого номера нет", show_alert=True)
            return
        if stick.status == UsedStickStatus.RESERVED:
            await callback.answer("Сначала отмени бронь", show_alert=True)
            return
        if not await _swap_status(
            session, stick.id, UsedStickStatus.AVAILABLE, UsedStickStatus.WRITTEN_OFF
        ):
            await callback.answer("Уже не в колоде", show_alert=True)
            return
        code = stick_code(stick.id)
        await session.commit()
    await callback.answer("Списал")
    if callback.message is None:
        return
    note = f"Списана. Клюшка {code}."
    if callback.message.photo:
        await callback.message.edit_caption(caption=note, reply_markup=None)
        return
    await callback.message.edit_text(note, reply_markup=None)


@router.callback_query(ShopCB.filter(F.action == "woff_no"))
async def cancel_used_writeoff(callback: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await callback.answer()
    if callback.message is None:
        return
    if callback.message.photo:
        await callback.message.edit_caption(caption="Не списал.", reply_markup=None)
        await callback.message.answer("Сервис", reply_markup=service_menu())
        return
    await callback.message.edit_text("Сервис", reply_markup=service_menu())


def _journal_label(stick_id: int, kind: str, grip: str, *, sale: bool) -> str:
    title = "Продажа" if sale else "Добавил"
    return (
        f"{title} · {KIND_LABELS.get(kind, kind)} · "
        f"{GRIP_LABELS.get(grip, grip)} · #{stick_code(stick_id)}"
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


def _close_mark(sold: bool) -> str:
    return "✅ Заказ подтвержден" if sold else "❌ Заказ отменен"


@router.callback_query(ShopCB.filter(F.action.in_({"used_sale", "used_cancel"})))
async def close_used(callback: CallbackQuery, callback_data: ShopCB) -> None:
    """Старые карточки: в кнопке номер клюшки, заявку ищем по нему."""
    user = callback.from_user
    if not await _role_allows(user.id if user else None):
        await callback.answer("Только админ", show_alert=True)
        return
    sold = callback_data.action == "used_sale"
    async with shop_session_maker() as session:
        new = UsedStickStatus.SOLD if sold else UsedStickStatus.AVAILABLE
        if not await _swap_status(session, callback_data.item_id, UsedStickStatus.RESERVED, new):
            await callback.answer("Бронь уже закрыта", show_alert=True)
            return
        order_id = await _close_order(
            session,
            callback_data.item_id,
            UsedOrderStatus.WAITING,
            UsedOrderStatus.SOLD if sold else UsedOrderStatus.CANCELLED,
            callback.from_user.id,
        )
        await session.commit()
    await _mark_order_notices(
        callback.bot, _close_mark(sold), order_id=order_id, stick_id=callback_data.item_id
    )
    await callback.answer("Подтвердил" if sold else "Отменил")


@router.callback_query(ShopCB.filter(F.action.in_({"uo_sale", "uo_cancel"})))
async def close_order(callback: CallbackQuery, callback_data: ShopCB) -> None:
    """Новые карточки: в кнопке номер заявки."""
    user = callback.from_user
    if not await _role_allows(user.id if user else None):
        await callback.answer("Только админ", show_alert=True)
        return
    sold = callback_data.action == "uo_sale"
    async with shop_session_maker() as session:
        order = await session.get(UsedOrder, callback_data.item_id)
        if order is None or order.status != UsedOrderStatus.WAITING:
            await callback.answer("Бронь уже закрыта", show_alert=True)
            return
        stick_id = order.stick_id
        new = UsedStickStatus.SOLD if sold else UsedStickStatus.AVAILABLE
        if not await _swap_status(session, stick_id, UsedStickStatus.RESERVED, new):
            await callback.answer("Бронь уже закрыта", show_alert=True)
            return
        await _close_order(
            session,
            stick_id,
            UsedOrderStatus.WAITING,
            UsedOrderStatus.SOLD if sold else UsedOrderStatus.CANCELLED,
            callback.from_user.id,
        )
        await session.commit()
    await _mark_order_notices(
        callback.bot, _close_mark(sold), order_id=callback_data.item_id, stick_id=stick_id
    )
    await callback.answer("Подтвердил" if sold else "Отменил")


ORDERS_LIMIT = 50


def _age(created_at: datetime) -> str:
    if created_at.tzinfo is None:
        created_at = created_at.replace(tzinfo=timezone.utc)
    minutes = max(0, int((datetime.now(timezone.utc) - created_at).total_seconds() // 60))
    if minutes < 60:
        return f"{minutes} мин"
    if minutes < 60 * 24:
        return f"{minutes // 60} ч"
    return f"{minutes // (60 * 24)} д"


async def _waiting_orders() -> list[tuple[UsedOrder, UsedStick, Customer | None]]:
    async with shop_session_maker() as session:
        rows = (
            await session.execute(
                select(UsedOrder, UsedStick, Customer)
                .join(UsedStick, UsedStick.id == UsedOrder.stick_id)
                .outerjoin(Customer, Customer.id == UsedOrder.customer_id)
                .where(
                    UsedOrder.status == UsedOrderStatus.WAITING,
                    UsedStick.status == UsedStickStatus.RESERVED,
                )
                .order_by(UsedOrder.created_at, UsedOrder.id)
            )
        ).all()
        return [(order, stick, customer) for order, stick, customer in rows]


def _orders_view(rows: list[tuple[UsedOrder, UsedStick, Customer | None]]) -> tuple[str, InlineKeyboardMarkup | None]:
    if not rows:
        return "Заявок нет.", None
    builder = InlineKeyboardBuilder()
    for order, stick, customer in rows[:ORDERS_LIMIT]:
        grip = GRIP_LABELS.get(stick.grip, stick.grip).lower()
        label = f"#{stick_code(stick.id)} · {KIND_LABELS.get(stick.kind, stick.kind)} · {grip} · {_age(order.created_at)}"
        if customer is None:
            label = f"{label} · ?"
        builder.button(text=label, callback_data=ShopCB(action="uo_open", item_id=order.id).pack())
    builder.adjust(1)
    text = f"Заявок: {len(rows)}"
    if len(rows) > ORDERS_LIMIT:
        text = f"{text}. Показаны первые {ORDERS_LIMIT}, старые сверху."
    else:
        text = f"{text}. Старые сверху, «?» — покупатель неизвестен."
    return text, builder.as_markup()


@router.message(F.text == BTN_ORDERS)
async def open_orders(message: Message, state: FSMContext) -> None:
    if not await _staff_user(message):
        await message.answer("Нет доступа.", reply_markup=buyer_menu())
        return
    await state.clear()
    text, markup = _orders_view(await _waiting_orders())
    await message.answer(text, reply_markup=markup)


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
        if message is not None:
            text, markup = _orders_view(await _waiting_orders())
            try:
                await message.edit_text(text, reply_markup=markup)
            except TelegramBadRequest:
                pass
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
        await callback.message.answer_photo(stick.photos[0].file_id, caption=caption, reply_markup=markup)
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
    if not await _role_allows(callback.from_user.id if callback.from_user else None):
        await callback.answer("Нет доступа", show_alert=True)
        return
    async with shop_session_maker() as session:
        if not await _swap_status(
            session, callback_data.item_id, UsedStickStatus.SOLD, UsedStickStatus.AVAILABLE
        ):
            await callback.answer("Продажи нет", show_alert=True)
            return
        order_id = await _close_order(
            session,
            callback_data.item_id,
            UsedOrderStatus.SOLD,
            UsedOrderStatus.RETURNED,
            callback.from_user.id,
        )
        await session.commit()
    if order_id is not None:
        await _mark_order_notices(
            callback.bot,
            f"{_close_mark(True)}\n↩️ Продажа отменена, клюшка в колоде",
            order_id=order_id,
            stick_id=callback_data.item_id,
        )
    await callback.answer("Вернул в колоду")
    if callback.message:
        try:
            await callback.message.delete()
        except TelegramBadRequest:
            pass
