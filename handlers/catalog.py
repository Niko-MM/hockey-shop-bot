"""Витрина покупателя: вопросы каталога и бронь.

Запросов к базе здесь нет. Остаток — StockLoader, шаги — Pipeline,
карточка — CardPresenter, удержание — ReservationService, рассылка — StaffNotifier.
"""

from dataclasses import dataclass

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from sqlalchemy.ext.asyncio import AsyncSession

from db.shop_models import Customer, ReservationNotice, ShopReservation
from keyboards.callbacks import CatalogCB
from keyboards.catalog import card_keyboard, seller_keyboard, step_keyboard
from keyboards.menu import BTN_ACCESSORIES, BTN_GEAR, BTN_STICKS
from keyboards.shop import reservation_admin_keyboard
from services.catalog.card import CardPresenter, ProductCard
from services.catalog.pipeline import Pipeline
from services.catalog.reservation import ReservationService
from services.catalog.sections import GOALIE_BRANDS, SectionSpec, goalie_stub_text, section_spec
from services.catalog.selection import Selection
from services.catalog.steps import AttributeStep, Step
from services.catalog.stock import StockItem, StockLoader
from services.notify import StaffNotifier

router = Router()

_SECTION_BY_BUTTON = {
    BTN_STICKS: "sticks",
    BTN_GEAR: "gear",
    BTN_ACCESSORIES: "accessories",
}
# Эти шаги не пишут Selection: назад, бронь и вратарская заглушка.
_SERVICE_STEPS = frozenset({"back", "reserve", "goalie", "noop"})
_PRESENTER = CardPresenter()
_GONE = "Этого уже нет"
_RESTART = "Начни сначала"
_CANNOT_RESERVE = "Столько сейчас забронировать нельзя"
_ACCEPTED_TAIL = "Напишите продавцу, чтобы согласовать оплату."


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
    return bool(
        selection.category_id is not None
        or selection.brand_id is not None
        or selection.model_id is not None
        or selection.picked
        or selection.qty
    )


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


def _markup(
    step: Step,
    items: list[StockItem],
    selection: Selection,
    spec: SectionSpec,
) -> InlineKeyboardMarkup:
    """Кнопки шага. У клюшек под фирмами — вратарская строка, это не бренд каталога."""
    back = _has_progress(selection)
    options = step.options(items)
    if spec.goalie_stub is None or step.key != "brand":
        return step_keyboard(options, step.key, back=back)
    rows = [list(row) for row in step_keyboard(options, step.key, back=False).inline_keyboard]
    rows.append(
        [
            InlineKeyboardButton(
                text=spec.goalie_stub,
                callback_data=CatalogCB(step="noop").pack(),
            )
        ]
    )
    for index, brand in enumerate(GOALIE_BRANDS):
        rows.append(
            [
                InlineKeyboardButton(
                    text=brand,
                    callback_data=CatalogCB(step="goalie", value=index).pack(),
                )
            ]
        )
    if back:
        rows.append(
            [
                InlineKeyboardButton(
                    text="« Назад",
                    callback_data=CatalogCB(step="back").pack(),
                )
            ]
        )
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def _show(
    target: Message | CallbackQuery,
    text: str,
    markup: InlineKeyboardMarkup | None,
    photo: str | None,
) -> None:
    """Первый экран — новое сообщение. Дальше карточку и вопросы ведёт CardPresenter."""
    if isinstance(target, CallbackQuery):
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


async def _show_card(
    target: Message | CallbackQuery,
    items: list[StockItem],
    selection: Selection,
) -> None:
    card = ProductCard.from_items(items, selection)
    can_reserve = selection.qty > 0 and any(selection.matches(item) for item in items)
    await _show(target, card.text, card_keyboard(can_reserve), card.photo_file_id)


def _next_visible(
    pipeline: Pipeline,
    spec: SectionSpec,
    items: list[StockItem],
    selection: Selection,
) -> Step | None:
    """Следующий вопрос. Один вариант Pipeline выбирает сам.

    Бренд клюшек — исключение: под списком фирм есть вратарская строка,
    и её не видно, если единственный бренд выберется сам.
    """
    if spec.goalie_stub is not None and selection.brand_id is None:
        for step in spec.steps:
            if step.key == "brand":
                return step
    return pipeline.next_step(items, selection)


def _question(
    step: Step,
    selection: Selection,
    items: list[StockItem],
    spec: SectionSpec,
) -> str:
    """Пустые клюшки всё равно спрашивают фирму: ниже кнопки вратарей."""
    if spec.goalie_stub and step.key == "brand" and not items:
        return f"{spec.title}. Какая фирма?"
    return step.question(selection, items)


async def _show_next(
    target: Message | CallbackQuery,
    state: FSMContext,
    selection: Selection,
    items: list[StockItem],
) -> None:
    spec = _spec(selection, items)
    pipeline = Pipeline(spec)
    step = _next_visible(pipeline, spec, items, selection)
    await state.set_data(selection.to_state())
    if step is None:
        await _show_card(target, items, selection)
        return
    matched = pipeline.filter(items, selection)
    await _show(
        target,
        _question(step, selection, matched, spec),
        _markup(step, matched, selection, spec),
        None,
    )


def _staff_text(card: ProductCard, customer: Customer) -> str:
    buyer = customer.name or "Покупатель"
    nick = f"@{customer.username}" if customer.username else "не указан"
    return f"Новая бронь\n\nПокупатель: {buyer}\nНик: {nick}\n\n{card.text}"


async def _notify_staff(
    bot: Bot,
    session: AsyncSession,
    created: list[ShopReservation],
    card: ProductCard,
    customer: Customer,
) -> None:
    """Карточка владельцу и админам. Общий admin_message_id закрывает всю пачку партий."""
    if not created:
        return
    photos = [card.photo_file_id] if card.photo_file_id else None
    delivered = await StaffNotifier(bot, session).send(
        _staff_text(card, customer),
        reservation_admin_keyboard(created[0].id),
        photos,
    )
    if not delivered:
        return
    chat_id, message_id, _kind = delivered[0]
    for item in created:
        item.admin_chat_id = chat_id
        item.admin_message_id = message_id
    session.add_all(
        [
            ReservationNotice(
                reservation_id=item.id,
                chat_id=sent_chat,
                message_id=sent_message,
                with_buttons=True,
            )
            for item in created
            for sent_chat, sent_message, _kind in delivered
        ]
    )


@router.message(F.text.in_(_SECTION_BY_BUTTON))
async def open_section(message: Message, state: FSMContext, session: AsyncSession) -> None:
    section = _SECTION_BY_BUTTON.get(message.text or "")
    if section is None:
        return
    selection = Selection(section=section)
    items = await StockLoader().load(session, section)
    await _show_next(message, state, selection, items)


@router.callback_query(CatalogCB.filter(F.step == "noop"))
async def ignore_goalie_title(callback: CallbackQuery) -> None:
    await callback.answer()


@router.callback_query(CatalogCB.filter(F.step == "goalie"))
async def show_goalie(
    callback: CallbackQuery,
    callback_data: CatalogCB,
    state: FSMContext,
    session: AsyncSession,
) -> None:
    """Вратарские фирмы — заглушка. В выбор каталога они не записываются."""
    data = await state.get_data()
    selection = _from_state(data)
    if selection is None or callback_data.value not in range(len(GOALIE_BRANDS)):
        await callback.answer(_RESTART, show_alert=True)
        return
    items = await StockLoader().load(session, selection.section)
    if _spec(selection, items).goalie_stub is None:
        await callback.answer(_GONE, show_alert=True)
        return
    brand = GOALIE_BRANDS[callback_data.value]
    saved = selection.to_state()
    saved["goalie"] = brand
    await state.set_data(saved)
    await _show(callback, goalie_stub_text(brand), step_keyboard([], "goalie", back=True), None)


@router.callback_query(CatalogCB.filter(F.step == "back"))
async def go_back(callback: CallbackQuery, state: FSMContext, session: AsyncSession) -> None:
    data = await state.get_data()
    selection = _from_state(data)
    if selection is None:
        await callback.answer(_RESTART, show_alert=True)
        return
    items = await StockLoader().load(session, selection.section)
    if data.get("goalie"):
        await _show_next(callback, state, selection, items)
        return
    Pipeline(_spec(selection, items)).back(selection)
    await _show_next(callback, state, selection, items)


@router.callback_query(CatalogCB.filter(F.step == "reserve"))
async def reserve(
    callback: CallbackQuery,
    state: FSMContext,
    session: AsyncSession,
) -> None:
    data = await state.get_data()
    selection = _from_state(data)
    if selection is None or data.get("goalie") or selection.qty <= 0:
        await callback.answer(_CANNOT_RESERVE, show_alert=True)
        return
    items = await StockLoader().load(session, selection.section)
    card = ProductCard.from_items(items, selection)
    service = ReservationService(session)
    customer = await service.customer_for(callback.from_user)
    created = [] if customer is None else await service.reserve(selection, customer)
    if customer is None or not created:
        await callback.answer(_CANNOT_RESERVE, show_alert=True)
        return
    await _notify_staff(callback.bot, session, created, card, customer)
    accepted = f"Заказ принят\n\n{card.seller_text}\n\n{_ACCEPTED_TAIL}"
    await _show(callback, accepted, seller_keyboard(card.seller_text), card.photo_file_id)
    await state.clear()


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
