from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from urllib.parse import quote

from aiogram import Bot, F, Router
from aiogram.enums import ChatMemberStatus
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, FSInputFile, InlineKeyboardButton, InlineKeyboardMarkup, Message
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from config import settings
from db.shop_engine import shop_session_maker
from db.shop_models import (
    AttributeValue,
    Brand,
    Category,
    CategoryAttribute,
    Customer,
    DirectTopic,
    ProductModel,
    ReservationNotice,
    ReservationStatus,
    ShopBatch,
    ShopReservation,
    Variant,
    VariantValue,
)
from keyboards.callbacks import ShopCB
from keyboards.menu import BTN_ACCESSORIES, BTN_AS_BUYER, BTN_GEAR, BTN_STICKS, SWITCH_TEXT, buyer_menu
from keyboards.shop import (
    gear_keyboard,
    gear_step_keyboard,
    reservation_admin_keyboard,
    shop_keyboard,
    stick_brand_keyboard,
)
from utils.money import format_money

router = Router()

STANDARD = "Стандарт"
MAX_STICKS = 3
FLYLITE_BLUE_PHOTO = Path(__file__).resolve().parents[1] / "data" / "photos" / "flylite-blue.png"


@dataclass(frozen=True)
class Stick:
    brand_id: int
    brand: str
    model_id: int
    model: str
    grip_id: int | None
    grip: str | None
    color_id: int | None
    color: str | None
    flex_id: int
    flex: str
    curve_id: int
    curve: str
    batch_id: int
    qty: int
    price: Decimal


def _qty(rows: list[Stick]) -> int:
    return sum(item.qty for item in rows)


def _label(name: str, qty: int) -> str:
    del qty
    return name


def _filter(
    rows: list[Stick],
    *,
    brand_id: int | None = None,
    model_id: int | None = None,
    grip_picked: bool = False,
    grip_id: int | None = None,
    color_picked: bool = False,
    color_id: int | None = None,
    flex_id: int | None = None,
) -> list[Stick]:
    picked: list[Stick] = []
    for item in rows:
        if brand_id is not None and item.brand_id != brand_id:
            continue
        if model_id is not None and item.model_id != model_id:
            continue
        if grip_picked and item.grip_id != grip_id:
            continue
        if color_picked and item.color_id != color_id:
            continue
        if flex_id is not None and item.flex_id != flex_id:
            continue
        picked.append(item)
    return picked


async def _sticks(session: AsyncSession) -> list[Stick]:
    category_id = await session.scalar(select(Category.id).where(Category.name == "Клюшки"))
    if category_id is None:
        return []
    attributes = {
        row.name: row.id
        for row in (
            await session.execute(
                select(CategoryAttribute.name, CategoryAttribute.id).where(
                    CategoryAttribute.category_id == category_id
                )
            )
        ).all()
    }
    flex_attr = attributes.get("Флекс")
    curve_attr = attributes.get("Загиб")
    color_attr = attributes.get("Цвет")
    grip_attr = attributes.get("Хват")
    if flex_attr is None or curve_attr is None:
        return []

    variant_rows = (
        await session.execute(
            select(Variant.id, ProductModel.id, ProductModel.name, Brand.id, Brand.name)
            .join(ProductModel, ProductModel.id == Variant.model_id)
            .join(Brand, Brand.id == ProductModel.brand_id)
            .where(ProductModel.category_id == category_id)
        )
    ).all()
    if not variant_rows:
        return []
    variant_ids = [row[0] for row in variant_rows]
    value_rows = (
        await session.execute(
            select(
                VariantValue.variant_id,
                VariantValue.attribute_id,
                AttributeValue.id,
                AttributeValue.value,
            ).join(AttributeValue, AttributeValue.id == VariantValue.value_id)
            .where(VariantValue.variant_id.in_(variant_ids))
        )
    ).all()
    by_variant: dict[int, dict[int, tuple[int, str]]] = {}
    for variant_id, attribute_id, value_id, value in value_rows:
        by_variant.setdefault(variant_id, {})[attribute_id] = (value_id, value)

    batches = (
        await session.execute(select(ShopBatch).where(ShopBatch.variant_id.in_(variant_ids)))
    ).scalars().all()
    sticks: list[Stick] = []
    info = {row[0]: row for row in variant_rows}
    for batch in batches:
        held = await session.scalar(
            select(func.coalesce(func.sum(ShopReservation.quantity), 0)).where(
                ShopReservation.batch_id == batch.id,
                ShopReservation.status == ReservationStatus.WAITING,
            )
        )
        free = batch.remaining_quantity - int(held or 0)
        if free <= 0:
            continue
        values = by_variant.get(batch.variant_id, {})
        flex = values.get(flex_attr)
        curve = values.get(curve_attr)
        if flex is None or curve is None:
            continue
        color = values.get(color_attr) if color_attr is not None else None
        grip = values.get(grip_attr) if grip_attr is not None else None
        variant_id, model_id, model_name, brand_id, brand_name = info[batch.variant_id]
        del variant_id
        sticks.append(
            Stick(
                brand_id=brand_id,
                brand=brand_name,
                model_id=model_id,
                model=model_name,
                grip_id=None if grip is None else grip[0],
                grip=None if grip is None else grip[1],
                color_id=None if color is None else color[0],
                color=None if color is None else color[1],
                flex_id=flex[0],
                flex=flex[1],
                curve_id=curve[0],
                curve=curve[1],
                batch_id=batch.id,
                qty=free,
                price=batch.sell_price,
            )
        )
    return sticks


def _is_flylite_blue(rows: list[Stick]) -> bool:
    item = rows[0]
    return item.brand == "Bauer" and item.model == "Flylite" and item.color == "Синий"


async def _edit(callback: CallbackQuery, text: str, markup) -> None:
    await callback.answer()
    message = callback.message
    if message is None:
        return
    if message.photo:
        await message.edit_caption(caption=text, reply_markup=markup)
        return
    await message.edit_text(text, reply_markup=markup)


async def _show_flylite_photo(callback: CallbackQuery, text: str, markup) -> None:
    await callback.answer()
    message = callback.message
    if message is None:
        return
    if message.photo:
        await message.edit_caption(caption=text, reply_markup=markup)
        return
    try:
        await message.edit_reply_markup(reply_markup=None)
    except TelegramBadRequest:
        pass
    await message.answer_photo(FSInputFile(FLYLITE_BLUE_PHOTO), caption=text, reply_markup=markup)


def _grouped(rows: list[Stick], key) -> list[tuple[int, str, int]]:
    buckets: dict[int, tuple[str, int]] = {}
    for item in rows:
        item_id, name = key(item)
        current = buckets.get(item_id)
        buckets[item_id] = (name, item.qty if current is None else current[1] + item.qty)
    return [(item_id, name, qty) for item_id, (name, qty) in buckets.items() if qty > 0]


async def _show_brands(target: Message | CallbackQuery, session: AsyncSession, state: FSMContext) -> None:
    await state.set_data({})
    rows = await _sticks(session)
    brands = _grouped(rows, lambda item: (item.brand_id, item.brand))
    brands.sort(key=lambda item: item[1])
    text = "Клюшки. Какая фирма?"
    markup = stick_brand_keyboard([(item_id, _label(name, qty)) for item_id, name, qty in brands])
    if isinstance(target, Message):
        await target.answer(text, reply_markup=markup)
        return
    await _edit(target, text, markup)


async def _show_models(callback: CallbackQuery, session: AsyncSession, rows: list[Stick]) -> None:
    models = _grouped(rows, lambda item: (item.model_id, item.model))
    models.sort(key=lambda item: item[1])
    brand = rows[0].brand if rows else "Клюшки"
    await _edit(
        callback,
        f"Клюшки · {brand}. Какая модель?",
        shop_keyboard(
            [(item_id, _label(name, qty)) for item_id, name, qty in models],
            "model",
            back=True,
        ),
    )


async def _show_grips(callback: CallbackQuery, session: AsyncSession, state: FSMContext, rows: list[Stick]) -> None:
    grips = _grouped(rows, lambda item: (item.grip_id or 0, item.grip or "Хват"))
    if len(grips) <= 1:
        only = rows[0].grip_id if rows else None
        await state.update_data(grip_picked=True, grip_id=only, asked_grip=False)
        await _show_colors(callback, session, state, rows)
        return
    grips.sort(key=lambda item: item[1])
    await state.update_data(asked_grip=True)
    await _edit(
        callback,
        f"{rows[0].model}. Какой хват?",
        shop_keyboard(
            [(item_id, _label(name, qty)) for item_id, name, qty in grips],
            "grip",
            back=True,
        ),
    )


def _has_real_color(rows: list[Stick]) -> bool:
    return any(item.color_id is not None for item in rows)


async def _show_colors(callback: CallbackQuery, session: AsyncSession, state: FSMContext, rows: list[Stick]) -> None:
    if not _has_real_color(rows):
        await state.update_data(color_picked=True, color_id=None, asked_color=False)
        await _show_flexes(callback, session, state, rows)
        return
    colors = _grouped(
        rows,
        lambda item: (item.color_id or 0, item.color or STANDARD),
    )
    colors.sort(key=lambda item: (item[0] == 0, item[1]))
    model = rows[0].model
    await state.update_data(asked_color=True)
    await _edit(
        callback,
        f"{model}. Какой цвет?",
        shop_keyboard(
            [(item_id, _label(name, qty)) for item_id, name, qty in colors],
            "color",
            back=True,
        ),
    )


def _flex_sort(item: tuple[int, str, int]) -> tuple[int, str]:
    name = item[1]
    return (int(name) if name.isdigit() else 10**9, name)


async def _show_flexes(
    callback: CallbackQuery,
    session: AsyncSession,
    state: FSMContext,
    rows: list[Stick],
) -> None:
    del session
    flexes = _grouped(rows, lambda item: (item.flex_id, item.flex))
    flexes.sort(key=_flex_sort)
    text = f"{rows[0].model}. Какой флекс?"
    markup = shop_keyboard(
        [(item_id, _label(name, qty)) for item_id, name, qty in flexes],
        "flex",
        back=True,
    )
    if _is_flylite_blue(rows) and FLYLITE_BLUE_PHOTO.exists():
        await _show_flylite_photo(callback, text, markup)
        return
    await _edit(callback, text, markup)


async def _show_curves(callback: CallbackQuery, rows: list[Stick]) -> None:
    curves = _grouped(rows, lambda item: (item.curve_id, item.curve))
    curves.sort(key=lambda item: item[1])
    await _edit(
        callback,
        f"{rows[0].model} · флекс {rows[0].flex}. Какой загиб?",
        shop_keyboard(
            [(item_id, _label(name, qty)) for item_id, name, qty in curves],
            "curve",
            back=True,
        ),
    )


def _stick_word(qty: int) -> str:
    if qty == 1:
        return "клюшку"
    return "клюшки"


def _choice_lines(item: Stick) -> list[str]:
    lines = [f"{item.brand} · {item.model}"]
    if item.grip:
        lines.append(f"Хват: {item.grip}")
    if item.color_id is not None:
        lines.append(f"Цвет: {item.color}")
    lines.append(f"Флекс: {item.flex}")
    lines.append(f"Загиб: {item.curve}")
    return lines


def _order_sum(rows: list[Stick], qty: int) -> Decimal:
    left = qty
    total = Decimal("0")
    for item in rows:
        take = min(left, item.qty)
        total += item.price * take
        left -= take
        if left <= 0:
            break
    return total


async def _show_qty(callback: CallbackQuery, state: FSMContext, rows: list[Stick]) -> None:
    free = min(MAX_STICKS, _qty(rows))
    await state.update_data(qty=None, can_reserve=False)
    if free <= 0:
        await callback.answer("Столько сейчас забронировать нельзя", show_alert=True)
        return
    await _edit(
        callback,
        f"{rows[0].model}. Сколько клюшек?",
        shop_keyboard([(number, str(number)) for number in range(1, free + 1)], "qty", back=True),
    )


async def _show_offer(callback: CallbackQuery, state: FSMContext, rows: list[Stick], qty: int) -> None:
    item = rows[0]
    lines = _choice_lines(item)
    lines.append(format_money(_order_sum(rows, qty)))
    card = "\n".join(lines)
    user = callback.from_user
    buyer = user.full_name if user is not None and user.full_name else "Покупатель"
    nick = f"@{user.username}" if user is not None and user.username else "не указан"
    reserve_text = (
        f"Здравствуйте! Хочу забронировать {qty} {_stick_word(qty)}.\n\n"
        f"{card}\n"
        f"Количество: {qty}\n"
        f"Покупатель: {buyer}\n"
        f"Ник: {nick}"
    )
    await state.update_data(can_reserve=True, qty=qty, reserve_text=reserve_text)
    await _edit(
        callback,
        f"{card}\n\nКоличество: {qty}",
        shop_keyboard([], "curve", back=True, reserve=True),
    )


async def _rows_for(session: AsyncSession, data: dict, *, flex: bool = False) -> list[Stick]:
    return _filter(
        await _sticks(session),
        brand_id=data.get("brand_id"),
        model_id=data.get("model_id"),
        grip_picked=bool(data.get("grip_picked")),
        grip_id=data.get("grip_id"),
        color_picked=bool(data.get("color_picked")),
        color_id=data.get("color_id"),
        flex_id=data.get("flex_id") if flex else None,
    )


_CLOSED = "⏳ Раздел в разработке"


@router.message(F.text.in_({BTN_STICKS, BTN_GEAR, BTN_ACCESSORIES}))
async def closed_section(message: Message) -> None:
    await message.answer(_CLOSED, reply_markup=buyer_menu())


@router.message(Command("shop"))
@router.message(F.text == BTN_AS_BUYER)
async def open_buyer_menu(message: Message, state: FSMContext) -> None:
    await state.clear()
    await message.answer(SWITCH_TEXT, reply_markup=buyer_menu())


@router.callback_query(ShopCB.filter(F.action == "noop"))
async def ignore_section(callback: CallbackQuery) -> None:
    await callback.answer()


@router.callback_query(ShopCB.filter(F.action == "goalie"))
async def goalie_stub(callback: CallbackQuery, callback_data: ShopCB, state: FSMContext) -> None:
    await state.set_data({})
    names = {1: "Bauer", 2: "CCM"}
    name = names.get(callback_data.item_id, "Вратарские")
    await _edit(
        callback,
        f"Вратарские клюшки · {name}.\n\nПока нет.",
        shop_keyboard([], "brand", back=True),
    )


@router.callback_query(ShopCB.filter(F.action == "brand"))
async def pick_brand(callback: CallbackQuery, callback_data: ShopCB, state: FSMContext) -> None:
    await state.set_data({"brand_id": callback_data.item_id})
    async with shop_session_maker() as session:
        rows = _filter(await _sticks(session), brand_id=callback_data.item_id)
        if not rows:
            await callback.answer("Этих клюшек уже нет", show_alert=True)
            return
        await _show_models(callback, session, rows)


@router.callback_query(ShopCB.filter(F.action == "model"))
async def pick_model(callback: CallbackQuery, callback_data: ShopCB, state: FSMContext) -> None:
    data = await state.get_data()
    await state.update_data(
        model_id=callback_data.item_id,
        grip_picked=False,
        grip_id=None,
        asked_grip=False,
        color_picked=False,
        color_id=None,
        asked_color=False,
        flex_id=None,
        curve_id=None,
        can_reserve=False,
    )
    async with shop_session_maker() as session:
        rows = _filter(
            await _sticks(session),
            brand_id=data.get("brand_id"),
            model_id=callback_data.item_id,
        )
        if not rows:
            await callback.answer("Этой модели уже нет", show_alert=True)
            return
        await _show_grips(callback, session, state, rows)


@router.callback_query(ShopCB.filter(F.action == "grip"))
async def pick_grip(callback: CallbackQuery, callback_data: ShopCB, state: FSMContext) -> None:
    grip_id = callback_data.item_id or None
    await state.update_data(
        grip_picked=True,
        grip_id=grip_id,
        color_picked=False,
        color_id=None,
        flex_id=None,
        curve_id=None,
        can_reserve=False,
    )
    data = await state.get_data()
    async with shop_session_maker() as session:
        rows = await _rows_for(session, data)
        if not rows:
            await callback.answer("Этого хвата уже нет", show_alert=True)
            return
        await _show_colors(callback, session, state, rows)


@router.callback_query(ShopCB.filter(F.action == "color"))
async def pick_color(callback: CallbackQuery, callback_data: ShopCB, state: FSMContext) -> None:
    color_id = callback_data.item_id or None
    await state.update_data(color_picked=True, color_id=color_id, flex_id=None, curve_id=None)
    data = await state.get_data()
    async with shop_session_maker() as session:
        rows = await _rows_for(session, data)
        if not rows:
            await callback.answer("Этого цвета уже нет", show_alert=True)
            return
        await _show_flexes(callback, session, state, rows)


@router.callback_query(ShopCB.filter(F.action == "flex"))
async def pick_flex(callback: CallbackQuery, callback_data: ShopCB, state: FSMContext) -> None:
    await state.update_data(flex_id=callback_data.item_id, curve_id=None, can_reserve=False)
    data = await state.get_data()
    async with shop_session_maker() as session:
        rows = await _rows_for(session, data, flex=True)
        if not rows:
            await callback.answer("Этого флекса уже нет", show_alert=True)
            return
        await _show_curves(callback, rows)


@router.callback_query(ShopCB.filter(F.action == "curve"))
async def pick_curve(callback: CallbackQuery, callback_data: ShopCB, state: FSMContext) -> None:
    await state.update_data(curve_id=callback_data.item_id)
    data = await state.get_data()
    async with shop_session_maker() as session:
        rows = _filter(
            await _sticks(session),
            brand_id=data.get("brand_id"),
            model_id=data.get("model_id"),
            grip_picked=bool(data.get("grip_picked")),
            grip_id=data.get("grip_id"),
            color_picked=bool(data.get("color_picked")),
            color_id=data.get("color_id"),
            flex_id=data.get("flex_id"),
        )
        rows = [item for item in rows if item.curve_id == callback_data.item_id]
        if not rows:
            await callback.answer("Этого загиба уже нет", show_alert=True)
            return
        await _show_qty(callback, state, rows)


@router.callback_query(ShopCB.filter(F.action == "qty"))
async def pick_qty(callback: CallbackQuery, callback_data: ShopCB, state: FSMContext) -> None:
    data = await state.get_data()
    qty = callback_data.item_id
    if qty < 1 or qty > MAX_STICKS:
        await callback.answer("Столько сейчас забронировать нельзя", show_alert=True)
        return
    async with shop_session_maker() as session:
        rows = _filter(
            await _sticks(session),
            brand_id=data.get("brand_id"),
            model_id=data.get("model_id"),
            grip_picked=bool(data.get("grip_picked")),
            grip_id=data.get("grip_id"),
            color_picked=bool(data.get("color_picked")),
            color_id=data.get("color_id"),
            flex_id=data.get("flex_id"),
        )
        rows = [item for item in rows if item.curve_id == data.get("curve_id")]
        if _qty(rows) < qty:
            await callback.answer("Столько сейчас забронировать нельзя", show_alert=True)
            return
        await _show_offer(callback, state, rows, qty)


async def _customer(session: AsyncSession, callback: CallbackQuery) -> Customer | None:
    user = callback.from_user
    if user is None:
        return None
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


async def _channel_lines(session: AsyncSession, reservation: ShopReservation) -> list[str]:
    batch = await session.get(ShopBatch, reservation.batch_id)
    if batch is None:
        return []
    variant = await session.get(Variant, batch.variant_id)
    if variant is None:
        return []
    model = await session.get(ProductModel, variant.model_id)
    brand = await session.get(Brand, model.brand_id) if model is not None else None
    lines = [f"{brand.name} · {model.name}"] if brand is not None and model is not None else []
    value_rows = (
        await session.execute(
            select(CategoryAttribute.name, AttributeValue.value)
            .join(VariantValue, VariantValue.attribute_id == CategoryAttribute.id)
            .join(AttributeValue, AttributeValue.id == VariantValue.value_id)
            .where(VariantValue.variant_id == variant.id)
            .order_by(CategoryAttribute.position)
        )
    ).all()
    lines.extend(f"{name}: {value}" for name, value in value_rows)
    return lines


def _seller_keyboard(text: str) -> InlineKeyboardMarkup | None:
    nick = settings.seller_chat.strip().lstrip("@")
    if not nick:
        return None
    url = f"https://t.me/{nick}?text={quote(text)}"
    return InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="Написать продавцу", url=url)]]
    )


def _notice_text(
    lines: list[str],
    quantity: int,
    total: Decimal,
    *,
    buyer: str,
    nick: str,
) -> str:
    tail = f"Количество: {quantity}"
    if total > 0:
        tail = f"{tail}\nСумма: {format_money(total)}"
    return "\n".join(
        [
            "Новая бронь",
            "",
            f"Покупатель: {buyer}",
            f"Ник: {nick}",
            "",
            *lines,
            "",
            tail,
        ]
    )


async def _remember_notice(
    session: AsyncSession,
    created: list[ShopReservation],
    chat_id: int,
    message_id: int,
    *,
    with_buttons: bool,
) -> None:
    for item in created:
        session.add(
            ReservationNotice(
                reservation_id=item.id,
                chat_id=chat_id,
                message_id=message_id,
                with_buttons=with_buttons,
            )
        )


async def _notify_channel(
    bot: Bot,
    session: AsyncSession,
    created: list[ShopReservation],
) -> None:
    if not settings.admin_chat or not created:
        return
    head = created[0]
    customer = await session.get(Customer, head.customer_id)
    lines = await _channel_lines(session, head)
    quantity = sum(item.quantity for item in created)
    total = sum((item.unit_price * item.quantity for item in created), Decimal("0"))
    admins = await bot.get_chat_administrators(settings.admin_chat)
    buyer = customer.name if customer is not None else "Покупатель"
    nick = f"@{customer.username}" if customer is not None and customer.username else "не указан"
    card = _notice_text(lines, quantity, total, buyer=buyer, nick=nick)
    first: tuple[int, int] | None = None
    for admin in admins:
        if admin.user.is_bot:
            continue
        try:
            sent = await bot.send_message(
                admin.user.id,
                card,
                reply_markup=reservation_admin_keyboard(head.id),
            )
        except TelegramForbiddenError:
            continue
        await _remember_notice(
            session,
            created,
            sent.chat.id,
            sent.message_id,
            with_buttons=True,
        )
        if first is None:
            first = (sent.chat.id, sent.message_id)
    if first is not None:
        for item in created:
            item.admin_chat_id = first[0]
            item.admin_message_id = first[1]


@router.message(F.chat.is_direct_messages)
async def remember_direct_topic(message: Message) -> None:
    topic = message.direct_messages_topic
    if topic is None or topic.user is None or not settings.admin_chat:
        return
    full = await message.bot.get_chat(message.chat.id)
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


async def _is_channel_admin(bot: Bot, user_id: int) -> bool:
    if not settings.admin_chat:
        return False
    member = await bot.get_chat_member(settings.admin_chat, user_id)
    return member.status in {ChatMemberStatus.ADMINISTRATOR, ChatMemberStatus.CREATOR}


async def _hold_sticks(
    session: AsyncSession,
    rows: list[Stick],
    qty: int,
    customer: Customer,
) -> list[ShopReservation]:
    left = qty
    created: list[ShopReservation] = []
    for item in rows:
        take = min(left, item.qty)
        if take <= 0:
            continue
        reservation = ShopReservation(
            batch_id=item.batch_id,
            customer_id=customer.id,
            quantity=take,
            unit_price=item.price,
            status=ReservationStatus.WAITING,
        )
        session.add(reservation)
        created.append(reservation)
        left -= take
        if left <= 0:
            await session.flush()
            return created
    return []


@router.callback_query(ShopCB.filter(F.action == "reserve"))
async def reserve(callback: CallbackQuery, state: FSMContext) -> None:
    data = await state.get_data()
    text = data.get("reserve_text")
    if not data.get("can_reserve") or not isinstance(text, str):
        await callback.answer("Сначала выбери загиб", show_alert=True)
        return
    if data.get("flow") != "gear":
        qty = data.get("qty")
        if not isinstance(qty, int):
            await callback.answer("Сначала выбери количество", show_alert=True)
            return
        async with shop_session_maker() as session:
            rows = _filter(
                await _sticks(session),
                brand_id=data.get("brand_id"),
                model_id=data.get("model_id"),
                grip_picked=bool(data.get("grip_picked")),
                grip_id=data.get("grip_id"),
                color_picked=bool(data.get("color_picked")),
                color_id=data.get("color_id"),
                flex_id=data.get("flex_id"),
            )
            rows = [item for item in rows if item.curve_id == data.get("curve_id")]
            customer = await _customer(session, callback)
            created = [] if customer is None else await _hold_sticks(session, rows, qty, customer)
            if customer is None or not created:
                await callback.answer("Столько сейчас забронировать нельзя", show_alert=True)
                return
            await _notify_channel(callback.bot, session, created)
            await session.commit()
    await callback.answer()
    message = callback.message
    if message is None:
        return
    seller = _seller_keyboard(text)
    shown = f"Заказ принят\n\n{text}\n\nНапишите продавцу, чтобы согласовать оплату."
    if message.photo:
        await message.edit_caption(caption=shown, reply_markup=seller)
    else:
        await message.edit_text(shown, reply_markup=seller)
    await state.update_data(can_reserve=False)


async def _close_reservation(
    session: AsyncSession,
    reservation: ShopReservation,
    *,
    sold: bool,
) -> list[ShopReservation]:
    if reservation.admin_message_id is None:
        group = [reservation]
    else:
        group = list(
            (
                await session.execute(
                    select(ShopReservation).where(
                        ShopReservation.admin_message_id == reservation.admin_message_id,
                        ShopReservation.status == ReservationStatus.WAITING,
                    )
                )
            )
            .scalars()
            .all()
        )
        if reservation not in group:
            group.append(reservation)
    now = datetime.now(timezone.utc)
    for item in group:
        if item.status != ReservationStatus.WAITING:
            continue
        if sold:
            batch = await session.get(ShopBatch, item.batch_id)
            if batch is not None:
                batch.remaining_quantity = max(0, batch.remaining_quantity - item.quantity)
            item.status = ReservationStatus.SOLD
        else:
            item.status = ReservationStatus.CANCELLED
        item.closed_at = now
    return group


@router.callback_query(ShopCB.filter(F.action == "sale"))
@router.callback_query(ShopCB.filter(F.action == "cancel"))
async def close_reservation(
    callback: CallbackQuery,
    callback_data: ShopCB,
) -> None:
    user = callback.from_user
    if user is None or not await _is_channel_admin(callback.bot, user.id):
        await callback.answer("Только админ канала", show_alert=True)
        return
    sold = callback_data.action == "sale"
    async with shop_session_maker() as session:
        reservation = await session.get(ShopReservation, callback_data.item_id)
        if reservation is None or reservation.status != ReservationStatus.WAITING:
            await callback.answer("Бронь уже закрыта", show_alert=True)
            return
        await _close_reservation(session, reservation, sold=sold)
        notices = list(
            (
                await session.execute(
                    select(ReservationNotice).where(
                        ReservationNotice.reservation_id == reservation.id
                    )
                )
            )
            .scalars()
            .all()
        )
        await session.commit()
    mark = "Продано" if sold else "Отмена"
    for notice in notices:
        try:
            if notice.with_buttons:
                await callback.bot.edit_message_text(
                    f"Бронь закрыта.\n\n{mark}",
                    chat_id=notice.chat_id,
                    message_id=notice.message_id,
                    reply_markup=None,
                )
            else:
                await callback.bot.edit_message_text(
                    f"Чек\n\n{mark}",
                    chat_id=notice.chat_id,
                    message_id=notice.message_id,
                )
        except TelegramBadRequest:
            continue
    await callback.answer("Продано" if sold else "Отменил")


@router.callback_query(ShopCB.filter(F.action == "back"))
async def go_back(callback: CallbackQuery, state: FSMContext) -> None:
    data = await state.get_data()
    async with shop_session_maker() as session:
        if data.get("qty") and data.get("flow") != "gear":
            await state.update_data(qty=None, can_reserve=False)
            fresh = await state.get_data()
            rows = _filter(
                await _sticks(session),
                brand_id=fresh.get("brand_id"),
                model_id=fresh.get("model_id"),
                grip_picked=bool(fresh.get("grip_picked")),
                grip_id=fresh.get("grip_id"),
                color_picked=bool(fresh.get("color_picked")),
                color_id=fresh.get("color_id"),
                flex_id=fresh.get("flex_id"),
            )
            rows = [item for item in rows if item.curve_id == fresh.get("curve_id")]
            if rows:
                await _show_qty(callback, state, rows)
                return
        if data.get("curve_id"):
            await state.update_data(curve_id=None, can_reserve=False)
            rows = await _rows_for(session, await state.get_data(), flex=True)
            if rows:
                await _show_curves(callback, rows)
                return
        if data.get("flex_id"):
            await state.update_data(flex_id=None, curve_id=None, can_reserve=False)
            rows = await _rows_for(session, await state.get_data())
            if rows:
                await _show_flexes(callback, session, state, rows)
                return
        if data.get("asked_color") and data.get("color_picked"):
            await state.update_data(color_picked=False, color_id=None, flex_id=None, curve_id=None)
            fresh = await state.get_data()
            rows = _filter(
                await _sticks(session),
                brand_id=fresh.get("brand_id"),
                model_id=fresh.get("model_id"),
                grip_picked=bool(fresh.get("grip_picked")),
                grip_id=fresh.get("grip_id"),
            )
            if rows:
                await _show_colors(callback, session, state, rows)
                return
        if data.get("asked_grip") and data.get("grip_picked"):
            await state.update_data(
                grip_picked=False,
                grip_id=None,
                color_picked=False,
                color_id=None,
                flex_id=None,
                curve_id=None,
            )
            rows = _filter(
                await _sticks(session),
                brand_id=data.get("brand_id"),
                model_id=data.get("model_id"),
            )
            if rows:
                await _show_grips(callback, session, state, rows)
                return
        if data.get("model_id"):
            await state.update_data(
                model_id=None,
                grip_picked=False,
                asked_grip=False,
                color_picked=False,
                asked_color=False,
                flex_id=None,
            )
            rows = _filter(await _sticks(session), brand_id=data.get("brand_id"))
            if rows:
                await _show_models(callback, session, rows)
                return
        await _show_brands(callback, session, state)


FORM_NAMES = (
    "Коньки",
    "Перчатки",
    "Шлемы",
    "Трусы",
    "Термо",
    "Налокотники",
    "Щитки",
    "Нагрудники",
)


@dataclass(frozen=True)
class Offer:
    brand_id: int
    brand: str
    model_id: int
    model: str
    values: tuple[tuple[int, int, str, str], ...]
    qty: int
    price: Decimal


def _picked_pairs(data: dict) -> list[list[int]]:
    raw = data.get("picked")
    if not isinstance(raw, list):
        return []
    return [pair for pair in raw if isinstance(pair, list) and len(pair) == 2]


def _match_offers(
    rows: list[Offer],
    *,
    brand_id: int | None = None,
    model_id: int | None = None,
    picked: list[list[int]] | None = None,
) -> list[Offer]:
    chosen = picked or []
    matched: list[Offer] = []
    for item in rows:
        if brand_id is not None and item.brand_id != brand_id:
            continue
        if model_id is not None and item.model_id != model_id:
            continue
        values = {(attr_id, value_id) for attr_id, value_id, _, _ in item.values}
        if all((pair[0], pair[1]) in values for pair in chosen):
            matched.append(item)
    return matched


def _offer_group(rows: list[Offer], key) -> list[tuple[int, str, int]]:
    buckets: dict[int, tuple[str, int]] = {}
    for item in rows:
        item_id, name = key(item)
        current = buckets.get(item_id)
        buckets[item_id] = (name, item.qty if current is None else current[1] + item.qty)
    return [(item_id, name, qty) for item_id, (name, qty) in buckets.items() if qty > 0]


async def _offers(session: AsyncSession, category_id: int) -> list[Offer]:
    names = {
        row.id: row.name
        for row in (
            await session.execute(
                select(CategoryAttribute.id, CategoryAttribute.name).where(
                    CategoryAttribute.category_id == category_id
                )
            )
        ).all()
    }
    variant_rows = (
        await session.execute(
            select(Variant.id, ProductModel.id, ProductModel.name, Brand.id, Brand.name)
            .join(ProductModel, ProductModel.id == Variant.model_id)
            .join(Brand, Brand.id == ProductModel.brand_id)
            .where(ProductModel.category_id == category_id)
        )
    ).all()
    if not variant_rows:
        return []
    variant_ids = [row[0] for row in variant_rows]
    value_rows = (
        await session.execute(
            select(
                VariantValue.variant_id,
                VariantValue.attribute_id,
                AttributeValue.id,
                AttributeValue.value,
            )
            .join(AttributeValue, AttributeValue.id == VariantValue.value_id)
            .where(VariantValue.variant_id.in_(variant_ids))
        )
    ).all()
    by_variant: dict[int, list[tuple[int, int, str, str]]] = {}
    for variant_id, attribute_id, value_id, value in value_rows:
        attr_name = names.get(attribute_id)
        if attr_name is None:
            continue
        by_variant.setdefault(variant_id, []).append((attribute_id, value_id, attr_name, value))
    batches = (
        await session.execute(select(ShopBatch).where(ShopBatch.variant_id.in_(variant_ids)))
    ).scalars().all()
    info = {row[0]: row for row in variant_rows}
    offers: list[Offer] = []
    for batch in batches:
        held = await session.scalar(
            select(func.coalesce(func.sum(ShopReservation.quantity), 0)).where(
                ShopReservation.batch_id == batch.id,
                ShopReservation.status == ReservationStatus.WAITING,
            )
        )
        free = batch.remaining_quantity - int(held or 0)
        if free <= 0 or batch.variant_id not in info:
            continue
        _, model_id, model_name, brand_id, brand_name = info[batch.variant_id]
        offers.append(
            Offer(
                brand_id=brand_id,
                brand=brand_name,
                model_id=model_id,
                model=model_name,
                values=tuple(by_variant.get(batch.variant_id, [])),
                qty=free,
                price=batch.sell_price,
            )
        )
    return offers


async def _attr_order(session: AsyncSession, category_id: int) -> list[tuple[int, str]]:
    rows = (
        await session.execute(
            select(CategoryAttribute.id, CategoryAttribute.name)
            .where(CategoryAttribute.category_id == category_id)
            .order_by(CategoryAttribute.position, CategoryAttribute.id)
        )
    ).all()
    return [(row.id, row.name) for row in rows]


def _next_attr(
    rows: list[Offer],
    order: list[tuple[int, str]],
    picked: list[list[int]],
) -> tuple[int, str] | None:
    done = {pair[0] for pair in picked}
    for attr_id, name in order:
        if attr_id in done:
            continue
        if any(value[0] == attr_id for item in rows for value in item.values):
            return attr_id, name
    return None


def _reserve_card(title: str, lines: list[str], price: str) -> str:
    body = "\n".join(lines)
    return (
        f"✅ Забронировал 1 шт\n\n{title}\n{body}\n{price}\n\n"
        "Бронь отправил в чат канала. Админ напишет там по оплате."
    )


async def _present(target: Message | CallbackQuery, text: str, markup) -> None:
    if isinstance(target, Message):
        await target.answer(text, reply_markup=markup)
        return
    await _edit(target, text, markup)


async def _show_form(target: Message | CallbackQuery, session: AsyncSession, state: FSMContext) -> None:
    await state.clear()
    found = (
        await session.execute(select(Category.id, Category.name).where(Category.name.in_(FORM_NAMES)))
    ).all()
    by_name = {name: item_id for item_id, name in found}
    items = [(by_name[name], name) for name in FORM_NAMES if name in by_name]
    await _present(target, "Форма. Что смотрим?", gear_keyboard(items))


async def _show_gear_step(target: Message | CallbackQuery, session: AsyncSession, state: FSMContext) -> None:
    data = await state.get_data()
    category_id = data.get("category_id")
    if not isinstance(category_id, int):
        return
    rows = _match_offers(
        await _offers(session, category_id),
        brand_id=data.get("brand_id"),
        model_id=data.get("model_id"),
        picked=_picked_pairs(data),
    )
    order = await _attr_order(session, category_id)
    title = data.get("category_name") or "Товар"
    if not data.get("brand_id"):
        brands = _offer_group(rows, lambda item: (item.brand_id, item.brand))
        brands.sort(key=lambda item: item[1])
        text = f"{title}. Какая фирма?" if brands else f"{title}.\n\nПока нет."
        await _present(
            target,
            text,
            gear_step_keyboard(
                [(item_id, _label(name, qty)) for item_id, name, qty in brands],
                "gbrand",
                back=data.get("gear_root") == "form",
            ),
        )
        return
    if not data.get("model_id"):
        if not rows:
            await _present(target, f"{title}.\n\nПока нет.", gear_step_keyboard([], "gbrand", back=True))
            return
        models = _offer_group(rows, lambda item: (item.model_id, item.model))
        models.sort(key=lambda item: item[1])
        await _present(
            target,
            f"{title} · {rows[0].brand}. Какая модель?",
            gear_step_keyboard(
                [(item_id, _label(name, qty)) for item_id, name, qty in models],
                "gmodel",
                back=True,
            ),
        )
        return
    nxt = _next_attr(rows, order, _picked_pairs(data))
    if nxt is not None and rows:
        attr_id, attr_name = nxt
        options: dict[int, tuple[str, int]] = {}
        for item in rows:
            for value_attr, value_id, _, value_name in item.values:
                if value_attr != attr_id:
                    continue
                current = options.get(value_id)
                options[value_id] = (
                    value_name,
                    item.qty if current is None else current[1] + item.qty,
                )
        await state.update_data(ask_attr=attr_id)
        await _present(
            target,
            f"{rows[0].model}. {attr_name}?",
            gear_step_keyboard(
                [(value_id, _label(name, qty)) for value_id, (name, qty) in options.items() if qty > 0],
                "gval",
                back=True,
            ),
        )
        return
    if not rows:
        await _present(target, f"{title}.\n\nПока нет.", gear_step_keyboard([], "gbrand", back=True))
        return
    item = rows[0]
    lines = [f"{item.brand} · {item.model}"]
    lines.extend(f"{name}: {value}" for _, _, name, value in item.values)
    lines.append(format_money(item.price))
    card = "\n".join(lines)
    await state.update_data(
        can_reserve=True,
        reserve_text=_reserve_card(f"{item.brand} · {item.model}", [
            f"{name}: {value}" for _, _, name, value in item.values
        ], format_money(item.price)),
    )
    await _present(
        target,
        f"{card}\n\n1 шт",
        gear_step_keyboard([], "gval", back=True, reserve=True),
    )


async def _open_named_category(
    target: Message | CallbackQuery,
    session: AsyncSession,
    state: FSMContext,
    name: str,
    root: str,
) -> None:
    category = await session.scalar(select(Category).where(Category.name == name))
    if category is None:
        await _present(target, f"{name}.\n\nПока нет.", None)
        return
    await state.set_data(
        {
            "flow": "gear",
            "gear_root": root,
            "category_id": category.id,
            "category_name": category.name,
            "picked": [],
        }
    )
    await _show_gear_step(target, session, state)


@router.callback_query(ShopCB.filter(F.action == "gcat"))
async def pick_gear_category(
    callback: CallbackQuery,
    callback_data: ShopCB,
    state: FSMContext,
) -> None:
    async with shop_session_maker() as session:
        category = await session.get(Category, callback_data.item_id)
        if category is None:
            await callback.answer("Категория не найдена", show_alert=True)
            return
        await state.set_data(
            {
                "flow": "gear",
                "gear_root": "form",
                "category_id": category.id,
                "category_name": category.name,
                "picked": [],
            }
        )
        await _show_gear_step(callback, session, state)


@router.callback_query(ShopCB.filter(F.action == "gbrand"))
async def pick_gear_brand(
    callback: CallbackQuery,
    callback_data: ShopCB,
    state: FSMContext,
) -> None:
    await state.update_data(brand_id=callback_data.item_id, model_id=None, picked=[])
    async with shop_session_maker() as session:
        await _show_gear_step(callback, session, state)


@router.callback_query(ShopCB.filter(F.action == "gmodel"))
async def pick_gear_model(
    callback: CallbackQuery,
    callback_data: ShopCB,
    state: FSMContext,
) -> None:
    await state.update_data(model_id=callback_data.item_id, picked=[])
    async with shop_session_maker() as session:
        await _show_gear_step(callback, session, state)


@router.callback_query(ShopCB.filter(F.action == "gval"))
async def pick_gear_value(
    callback: CallbackQuery,
    callback_data: ShopCB,
    state: FSMContext,
) -> None:
    data = await state.get_data()
    ask_attr = data.get("ask_attr")
    if not isinstance(ask_attr, int):
        await callback.answer("Начни сначала", show_alert=True)
        return
    picked = _picked_pairs(data)
    await state.update_data(picked=[*picked, [ask_attr, callback_data.item_id]])
    async with shop_session_maker() as session:
        await _show_gear_step(callback, session, state)


@router.callback_query(ShopCB.filter(F.action == "gback"))
async def gear_back(callback: CallbackQuery, state: FSMContext) -> None:
    data = await state.get_data()
    picked = _picked_pairs(data)
    if picked:
        await state.update_data(picked=picked[:-1], can_reserve=False)
        async with shop_session_maker() as session:
            await _show_gear_step(callback, session, state)
        return
    if data.get("model_id"):
        await state.update_data(model_id=None, can_reserve=False)
        async with shop_session_maker() as session:
            await _show_gear_step(callback, session, state)
        return
    if data.get("brand_id"):
        await state.update_data(brand_id=None, model_id=None, can_reserve=False)
        async with shop_session_maker() as session:
            await _show_gear_step(callback, session, state)
        return
    async with shop_session_maker() as session:
        if data.get("gear_root") == "form":
            await _show_form(callback, session, state)
            return
    await callback.answer()
