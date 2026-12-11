"""Витрина покупателя: вопросы каталога и бронь.

Запросов к базе здесь нет. Остаток — StockLoader, шаги — Pipeline,
карточка — CardPresenter, удержание — ReservationService, рассылка — StaffNotifier.
"""

from dataclasses import dataclass

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message
from sqlalchemy.ext.asyncio import AsyncSession

from db.shop_models import Customer, ReservationNotice, ShopReservation
from keyboards.callbacks import CatalogCB
from keyboards.catalog import confirm_keyboard, order_keyboard, seller_keyboard, step_keyboard
from keyboards.menu import BTN_ACCESSORIES, BTN_GEAR, BTN_STICKS
from keyboards.shop import reservation_admin_keyboard
from services.catalog.card import CardPresenter, ProductCard
from services.catalog.photo import photo_for
from services.catalog.pipeline import Pipeline
from services.catalog.reservation import ReservationService
from services.catalog.sections import SectionSpec, section_spec
from services.catalog.selection import Selection
from services.catalog.steps import AttributeStep, Step
from services.catalog.stock import StockItem, StockLoader
from services.checkout import CheckoutText
from services.notify import StaffNotifier
from services.order_code import order_code

router = Router()

_SECTION_BY_BUTTON = {
    BTN_STICKS: "sticks",
    BTN_GEAR: "gear",
    BTN_ACCESSORIES: "accessories",
}
# Эти шаги не пишут Selection: назад и оформление.
_SERVICE_STEPS = frozenset({"back", "checkout", "confirm"})
_PRESENTER = CardPresenter()
_GONE = "Этого уже нет"
_RESTART = "Начни сначала"
_CANNOT_RESERVE = "Столько сейчас забронировать нельзя"
_RESERVING = "Заявка уже оформляется"
_TELEGRAM_ERRORS = (TelegramBadRequest, TelegramForbiddenError)


@dataclass(frozen=True)
class _Field:
    """Поле категории для section_spec: id, имя и порядок."""

    id: int
    name: str
    position: int


def _fields(items: list[StockItem]) -> list[_Field]:
    """Порядок полей как в листе. Внутри партии остаток уже идёт по position.

    У партии может не быть какого-то поля, поэтому порядок склеивается со всех:
    если в одной партии цвет стоит перед размером, так он и остаётся.
    """
    names: dict[int, str] = {}
    earlier: dict[int, set[int]] = {}
    for item in items:
        seen: list[int] = []
        for attr_id, (_value_id, name, _raw) in item.values.items():
            names[attr_id] = name
            earlier.setdefault(attr_id, set()).update(seen)
            seen.append(attr_id)
    ordered: list[int] = []
    pending = set(names)
    while pending:
        ready = sorted(
            attr_id for attr_id in pending if earlier[attr_id].isdisjoint(pending)
        )
        if not ready:
            ready = [min(pending)]
        current = ready[0]
        ordered.append(current)
        pending.remove(current)
    return [
        _Field(attr_id, names[attr_id], position) for position, attr_id in enumerate(ordered)
    ]


def _spec(selection: Selection, items: list[StockItem]) -> SectionSpec:
    """Раздел по уже загруженному остатку. Поля формы — только выбранной категории."""
    scoped = items
    if selection.category_id is not None:
        scoped = [item for item in items if item.category_id == selection.category_id]
    return section_spec(selection.section, _fields(scoped))


def _from_state(data: dict) -> Selection | None:
    if not isinstance(data.get("section"), str):
        return None
    try:
        return Selection.from_state(data)
    except (TypeError, ValueError):
        return None


def _has_progress(selection: Selection) -> bool:
    """Есть ручной шаг. Автовыбор не даёт «Назад» на первом вопросе."""
    if selection.category_id is not None and "category" not in selection.auto:
        return True
    if selection.brand_id is not None and "brand" not in selection.auto:
        return True
    if selection.model_id is not None and "model" not in selection.auto:
        return True
    if any(f"attr:{attr_id}" not in selection.auto for attr_id, _value_id in selection.picked):
        return True
    return bool(selection.qty) and "qty" not in selection.auto


def _pending(spec: SectionSpec, items: list[StockItem], selection: Selection) -> Step | None:
    """Вопрос, который сейчас на экране. Единственный вариант сам не подставляется.

    Автовыбор делает Pipeline.next_step уже после ответа, иначе клик по последней
    кнопке шага потерялся бы.
    """
    matched = Pipeline(spec).filter(items, selection)
    for step in spec.steps:
        if step.is_done(selection):
            continue
        if not step.options(matched) and isinstance(step, AttributeStep):
            continue
        return step
    return None


async def _show(
    target: Message | CallbackQuery,
    text: str,
    markup: InlineKeyboardMarkup | None,
    photo: str | None,
) -> None:
    """Первый экран — новое сообщение. Дальше карточку и вопросы ведёт CardPresenter.

    Уже отвеченный колбэк (_ShownCallback) тоже правится через CardPresenter:
    повторный answer() не уходит в Telegram.
    """
    if not isinstance(target, Message):
        try:
            await _PRESENTER.show(target, text, markup, photo)
        except TelegramBadRequest as exc:
            if "message is not modified" not in str(exc).lower():
                raise
        return
    if photo:
        await target.answer_photo(photo, caption=text, reply_markup=markup)
        return
    await target.answer(text, reply_markup=markup)


class _ShownCallback:
    """Колбэк уже отвечен. CardPresenter не вызывает answer второй раз."""

    def __init__(self, message: Message | None) -> None:
        self.message = message

    async def answer(self, *_args, **_kwargs) -> None:
        return None


async def _edit_html(
    callback: CallbackQuery,
    text: str,
    markup: InlineKeyboardMarkup | None,
) -> None:
    """Правит текущее сообщение, фото не снимает."""
    message = callback.message
    if message is None:
        return
    try:
        if message.photo:
            await message.edit_caption(caption=text, reply_markup=markup, parse_mode="HTML")
        else:
            await message.edit_text(text, reply_markup=markup, parse_mode="HTML")
    except TelegramBadRequest as exc:
        if "message is not modified" not in str(exc).lower():
            raise


async def _ignore_telegram(call) -> bool:
    """Доставка в Telegram не должна ронять уже записанную бронь.

    False — сообщение не ушло, сессию после этого коммитить не нужно.
    """
    try:
        await call
    except _TELEGRAM_ERRORS:
        return False
    return True


async def _show_card(
    target: Message | CallbackQuery,
    items: list[StockItem],
    selection: Selection,
    photo: str | None,
) -> None:
    card = ProductCard.from_items(items, selection)
    await _show(target, card.text, order_keyboard(), photo)


async def _show_next(
    target: Message | CallbackQuery,
    state: FSMContext,
    selection: Selection,
    items: list[StockItem],
) -> None:
    spec = _spec(selection, items)
    pipeline = Pipeline(spec)
    step = pipeline.next_step(items, selection)
    await state.set_data(selection.to_state())
    photo = photo_for(items, selection)
    if step is None:
        await _show_card(target, items, selection, photo)
        return
    matched = pipeline.filter(items, selection)
    await _show(
        target,
        step.question(selection, matched),
        step_keyboard(step.options(matched), step.key, back=_has_progress(selection)),
        photo,
    )


def _reopen_stock(selection: Selection, items: list[StockItem]) -> None:
    """Снимает количество. Если вариант раскупили — ещё и шаги без остатка.

    pick убирает qty. Пока под выбор ничего нет, back снимает последний ручной
    шаг: дальше вопрос количества или фирмы, а не карточка «Пока нет» с «Оформить».
    """
    selection.pick("qty", 0)
    while items and not any(selection.matches(item) for item in items):
        before = selection.to_state()
        selection.back()
        if selection.to_state() == before:
            return


def _staff_text(card: ProductCard, customer: Customer, code: str) -> str:
    buyer = customer.name or "Покупатель"
    nick = f"@{customer.username}" if customer.username else "не указан"
    return f"Новая бронь {code}\n\nПокупатель: {buyer}\nНик: {nick}\n\n{card.text}"


async def _notify_staff(
    bot: Bot,
    session: AsyncSession,
    created: list[ShopReservation],
    card: ProductCard,
    customer: Customer,
    code: str,
) -> None:
    """Карточка владельцу и админам. Общий admin_message_id закрывает всю пачку партий."""
    if not created:
        return
    text = _staff_text(card, customer, code)
    photos = [card.photo_file_id] if card.photo_file_id else None
    delivered = await StaffNotifier(bot, session).send(
        text,
        reservation_admin_keyboard(created[0].id),
        photos,
    )
    if not delivered:
        return
    chat_id, message_id, _kind = delivered[0]
    for item in created:
        item.admin_chat_id = chat_id
        item.admin_message_id = message_id
    body = text[:1024]
    session.add_all(
        [
            ReservationNotice(
                reservation_id=item.id,
                chat_id=sent_chat,
                message_id=sent_message,
                with_buttons=True,
                body=body,
                kind=sent_kind,
            )
            for item in created
            for sent_chat, sent_message, sent_kind in delivered
        ]
    )


@router.message(F.text.in_(_SECTION_BY_BUTTON))
async def open_section(message: Message, state: FSMContext, session: AsyncSession) -> None:
    section = _SECTION_BY_BUTTON.get(message.text or "")
    if section is None:
        return
    selection = Selection(section=section)
    items = await StockLoader().load(session, section)
    # Мастер б/у и подтверждение импорта не должны остаться в state витрины.
    await state.clear()
    await _show_next(message, state, selection, items)


@router.callback_query(CatalogCB.filter(F.step == "back"))
async def go_back(callback: CallbackQuery, state: FSMContext, session: AsyncSession) -> None:
    data = await state.get_data()
    selection = _from_state(data)
    if selection is None:
        await callback.answer(_RESTART, show_alert=True)
        return
    items = await StockLoader().load(session, selection.section)
    if data.get("stage") == "confirm":
        await state.set_data(selection.to_state())
        await _show_card(callback, items, selection, photo_for(items, selection))
        return
    Pipeline(_spec(selection, items)).back(selection)
    await _show_next(callback, state, selection, items)


@router.callback_query(CatalogCB.filter(F.step == "checkout"))
async def checkout(
    callback: CallbackQuery,
    state: FSMContext,
    session: AsyncSession,
) -> None:
    selection = _from_state(await state.get_data())
    if selection is None:
        await callback.answer(_RESTART, show_alert=True)
        return
    if selection.qty <= 0:
        await callback.answer(_CANNOT_RESERVE, show_alert=True)
        return
    items = await StockLoader().load(session, selection.section)
    card = ProductCard.from_items(items, selection)
    data = selection.to_state()
    data["stage"] = "confirm"
    await state.set_data(data)
    await callback.answer()
    await _edit_html(callback, CheckoutText.confirm(card.text), confirm_keyboard())


@router.callback_query(CatalogCB.filter(F.step == "confirm"))
async def confirm_order(
    callback: CallbackQuery,
    state: FSMContext,
    session: AsyncSession,
) -> None:
    data = await state.get_data()
    if data.get("stage") == "reserving":
        await callback.answer(_RESERVING, show_alert=True)
        return
    selection = _from_state(data)
    if selection is None or data.get("stage") != "confirm":
        await callback.answer(_RESTART, show_alert=True)
        return
    if selection.qty <= 0:
        await callback.answer(_CANNOT_RESERVE, show_alert=True)
        return
    # До первого запроса в базу: повторный тап видит reserving и не пишет вторую бронь.
    await state.update_data(stage="reserving")
    items = await StockLoader().load(session, selection.section)
    card = ProductCard.from_items(items, selection)
    service = ReservationService(session)
    customer = await service.customer_for(callback.from_user)
    created = [] if customer is None else await service.reserve(selection, customer)
    if customer is None or not created:
        await session.commit()
        fresh = await StockLoader().load(session, selection.section)
        free = sum(item.free for item in fresh if selection.matches(item))
        if free < selection.qty:
            _reopen_stock(selection, fresh)
            await callback.answer(_CANNOT_RESERVE, show_alert=True)
            await _show_next(_ShownCallback(callback.message), state, selection, fresh)
            return
        await state.set_data(selection.to_state())
        fresh_card = ProductCard.from_items(fresh, selection)
        await callback.answer(_CANNOT_RESERVE, show_alert=True)
        try:
            await _PRESENTER.show(
                _ShownCallback(callback.message),
                fresh_card.text,
                order_keyboard(),
                photo_for(fresh, selection),
            )
        except TelegramBadRequest as exc:
            if "message is not modified" not in str(exc).lower():
                raise
        return
    order_no = int(created[0].order_no or created[0].id)
    code = order_code(order_no)
    await session.commit()
    await state.clear()
    await session.refresh(customer)
    for row in created:
        await session.refresh(row)
    if await _ignore_telegram(
        _notify_staff(callback.bot, session, created, card, customer, code)
    ):
        await session.commit()
    await _ignore_telegram(callback.answer())
    await _ignore_telegram(
        _edit_html(
            callback,
            CheckoutText.accepted_caption(card.text.splitlines(), code),
            seller_keyboard(card.seller_text),
        )
    )
    if callback.message is not None:
        await _ignore_telegram(
            callback.message.answer(
                CheckoutText.template(code),
                parse_mode="HTML",
            )
        )


@router.callback_query(CatalogCB.filter(F.step.not_in(_SERVICE_STEPS)))
async def pick_step(
    callback: CallbackQuery,
    callback_data: CatalogCB,
    state: FSMContext,
    session: AsyncSession,
) -> None:
    selection = _from_state(await state.get_data())
    if selection is None:
        await callback.answer(_RESTART, show_alert=True)
        return
    items = await StockLoader().load(session, selection.section)
    spec = _spec(selection, items)
    step = _pending(spec, items, selection)
    if step is None or step.key != callback_data.step:
        await callback.answer(_GONE, show_alert=True)
        return
    options = step.options(Pipeline(spec).filter(items, selection))
    if callback_data.value not in {option.id for option in options}:
        await callback.answer(_GONE, show_alert=True)
        return
    step.apply(selection, callback_data.value)
    await _show_next(callback, state, selection, items)
