"""Витрина покупателя: вопросы каталога и бронь.

Запросов к базе здесь нет. Остаток — StockLoader, шаги — Pipeline,
карточка — CardPresenter, удержание — ReservationService, рассылка — StaffNotifier.
Id сообщений текущего альбома лежат в FSM под ключом album.
Карточка-конфигуратор — под ключом cfg: комбинация, сообщение, версия и фото.
"""

import logging
from dataclasses import dataclass

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, InputMediaPhoto, Message
from sqlalchemy.ext.asyncio import AsyncSession

from db.shop_models import Customer, ReservationNotice, ShopReservation
from keyboards.callbacks import CatalogCB, CfgCB
from keyboards.catalog import (
    confirm_keyboard,
    configurator_keyboard,
    order_keyboard,
    step_keyboard,
)
from keyboards.menu import BTN_ACCESSORIES, BTN_GEAR, BTN_STICKS
from keyboards.shop import reservation_admin_keyboard
from services.catalog.card import CardPresenter, ProductCard
from services.catalog.config_card import ConfigCard
from services.catalog.config_screen import ConfigScreen, Shown
from services.catalog.configurator import (
    Config,
    initial,
    matched,
    model_items,
    refresh,
    step_qty,
    switch,
)
from services.catalog.display import display_name
from services.catalog.photo import photo_for, photos_for
from services.catalog.pipeline import Pipeline
from services.catalog.reservation import ReservationService
from services.catalog.sections import FieldSpec, SectionSpec, section_spec
from services.catalog.selection import Selection
from services.catalog.steps import AttributeStep, Step, empty_text
from services.catalog.stock import StockItem, StockLoader
from services.checkout import CheckoutText
from services.notify import StaffNotifier
from services.order_code import order_code

router = Router()
logger = logging.getLogger(__name__)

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
_CHANGED = "Наличие изменилось — проверьте карточку"
_STALE = "Эта карточка устарела. Откройте товар заново через меню ниже."
_MODEL_GONE = "Эта модель закончилась"
_MIN_QTY = "Минимум 1 шт"
# answerCallbackQuery принимает не больше 200 символов.
_TOAST_LIMIT = 200
_TELEGRAM_ERRORS = (TelegramAPIError,)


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


def _message_of(target: Message | CallbackQuery):
    """Сообщение экрана. У колбэка его может не быть."""
    if isinstance(target, Message):
        return target
    return getattr(target, "message", None)


def _album_ids(data: dict) -> list[int]:
    """Id альбома из FSM. Чужие значения не считаем сообщениями."""
    raw = data.get("album") or []
    if not isinstance(raw, (list, tuple)):
        return []
    return [item for item in raw if isinstance(item, int)]


async def _store_selection(state: FSMContext, selection: Selection, **extra) -> None:
    """Снимок выбора. album не затирается: «Назад» и следующий шаг снимают старый альбом."""
    current = await state.get_data()
    payload = selection.to_state()
    if "album" in current:
        payload["album"] = _album_ids(current)
    payload.update(extra)
    await state.set_data(payload)


async def _forget_album(target: Message | CallbackQuery, state: FSMContext) -> None:
    """Удаляет альбом из чата и очищает ключ album. Ошибка Telegram не останавливает экран."""
    data = await state.get_data()
    ids = _album_ids(data)
    message = _message_of(target)
    chat = getattr(message, "chat", None)
    chat_id = getattr(chat, "id", None)
    bot = getattr(message, "bot", None)
    if ids and bot is not None and isinstance(chat_id, int):
        try:
            await bot.delete_messages(chat_id, ids)
        except TelegramAPIError:
            pass
    await state.update_data(album=[])


async def _start_message(
    message: Message,
    text: str,
    markup: InlineKeyboardMarkup | None,
    photo: str | None,
    photos: tuple[str, ...],
    state: FSMContext,
) -> None:
    """Первый экран по Message. Два и больше снимка — альбом, затем текст с кнопками."""
    if photos and len(photos) >= 2:
        try:
            sent = await message.bot.send_media_group(
                message.chat.id,
                [InputMediaPhoto(media=file_id) for file_id in photos],
            )
        except TelegramBadRequest:
            await message.answer(text, reply_markup=markup)
            return
        await message.answer(text, reply_markup=markup)
        await state.update_data(album=[item.message_id for item in sent])
        return
    if photo:
        try:
            await message.answer_photo(photo, caption=text, reply_markup=markup)
        except TelegramBadRequest:
            await message.answer(text, reply_markup=markup)
        return
    await message.answer(text, reply_markup=markup)


async def _show(
    target: Message | CallbackQuery,
    text: str,
    markup: InlineKeyboardMarkup | None,
    photo: str | None,
    state: FSMContext,
    *,
    photos: tuple[str, ...],
    album: tuple[int, ...],
) -> None:
    """Первый экран — новое сообщение. Дальше карточку и вопросы ведёт CardPresenter.

    Уже отвеченный колбэк (_ShownCallback) тоже правится через CardPresenter:
    повторный answer() не уходит в Telegram. Возвращённые id альбома пишутся в FSM.
    """
    if isinstance(target, Message):
        await _start_message(target, text, markup, photo, photos, state)
        return
    try:
        new_album = await _PRESENTER.show(
            target,
            text,
            markup,
            photo,
            photos=photos,
            album=album,
        )
    except TelegramBadRequest as exc:
        if "message is not modified" not in str(exc).lower():
            raise
        return
    await state.update_data(album=list(new_album))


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
    except _TELEGRAM_ERRORS as exc:
        logger.warning("Сообщение Telegram не ушло: %s", exc)
        return False
    return True


async def _show_card(
    target: Message | CallbackQuery,
    items: list[StockItem],
    selection: Selection,
    state: FSMContext,
) -> None:
    data = await state.get_data()
    card = ProductCard.from_items(items, selection)
    await _show(
        target,
        card.text,
        order_keyboard(),
        photo_for(items, selection),
        state,
        photos=photos_for(items, selection),
        album=tuple(data.get("album", ())),
    )


async def _show_next(
    target: Message | CallbackQuery,
    state: FSMContext,
    selection: Selection,
    items: list[StockItem],
) -> None:
    if not items:
        await _forget_album(target, state)
    spec = _spec(selection, items)
    pipeline = Pipeline(spec)
    step = pipeline.next_step(items, selection)
    await _store_selection(state, selection)
    data = await state.get_data()
    photos = photos_for(items, selection)
    album = tuple(data.get("album", ()))
    photo = photo_for(items, selection)
    if step is None:
        await _show_card(target, items, selection, state)
        return
    matched = pipeline.filter(items, selection)
    await _show(
        target,
        step.question(selection, matched),
        step_keyboard(step.options(matched), step.key, back=_has_progress(selection)),
        photo,
        state,
        photos=photos,
        album=album,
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


def _staff_text(text_body: str, customer: Customer, code: str) -> str:
    buyer = customer.name or "Покупатель"
    nick = f"@{customer.username}" if customer.username else "не указан"
    return f"Новая бронь {code}\n\nПокупатель: {buyer}\nНик: {nick}\n\n{text_body}"


async def _notify_staff(
    bot: Bot,
    session: AsyncSession,
    created: list[ShopReservation],
    text_body: str,
    photo: str | None,
    customer: Customer,
    code: str,
) -> None:
    """Карточка владельцу и админам. Общий admin_message_id закрывает всю пачку партий.

    Одно фото, если оно есть. Альбом старой карточки сюда не уходит.
    """
    if not created:
        return
    text = _staff_text(text_body, customer, code)
    delivered = await StaffNotifier(bot, session).send(
        text,
        reservation_admin_keyboard(created[0].id),
        photos=(photo,) if photo else (),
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
    await _forget_album(message, state)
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
        await _store_selection(state, selection)
        if len(photos_for(items, selection)) >= 2:
            card = ProductCard.from_items(items, selection)
            await callback.answer()
            message = callback.message
            if message is not None:
                try:
                    await message.edit_text(card.text, reply_markup=order_keyboard())
                except TelegramBadRequest as exc:
                    if "message is not modified" not in str(exc).lower():
                        raise
            return
        await _show_card(callback, items, selection, state)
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
    await _store_selection(state, selection, stage="confirm")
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
    try:
        items = await StockLoader().load(session, selection.section)
        card = ProductCard.from_items(items, selection)
        service = ReservationService(session)
        customer = await service.customer_for(callback.from_user)
        created = [] if customer is None else await service.reserve(selection, customer)
    except Exception:
        await state.update_data(stage="confirm")
        raise
    if customer is None or not created:
        await session.commit()
        fresh = await StockLoader().load(session, selection.section)
        free = sum(item.free for item in fresh if selection.matches(item))
        if free < selection.qty:
            _reopen_stock(selection, fresh)
            await callback.answer(_CANNOT_RESERVE, show_alert=True)
            await _show_next(_ShownCallback(callback.message), state, selection, fresh)
            return
        await _store_selection(state, selection)
        await callback.answer(_CANNOT_RESERVE, show_alert=True)
        await _show_card(_ShownCallback(callback.message), fresh, selection, state)
        return
    order_no = int(created[0].order_no or created[0].id)
    code = order_code(order_no)
    await session.commit()
    await state.clear()
    await session.refresh(customer)
    for row in created:
        await session.refresh(row)
    first_photo = card.photo_file_ids[:1]
    if await _ignore_telegram(
        _notify_staff(
            callback.bot,
            session,
            created,
            card.text,
            first_photo[0] if first_photo else None,
            customer,
            code,
        )
    ):
        await session.commit()
    await _ignore_telegram(callback.answer())
    await _ignore_telegram(
        _edit_html(
            callback,
            CheckoutText.accepted_caption(card.text.splitlines(), code),
            None,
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


def _model_stock(items: list[StockItem], model_id: int | None) -> list[StockItem]:
    """Свободные партии модели. Модель ещё не выбрана — пусто."""
    if model_id is None:
        return []
    return model_items(items, model_id)


def _drop_card_steps(selection: Selection) -> None:
    """Поля и количество с карточки не остаются шагом навигации."""
    selection.picked = []
    selection.qty = 0
    selection.auto.difference_update(
        {key for key in selection.auto if key == "qty" or key.startswith("attr:")}
    )


async def _back_to_list(
    target: Message | CallbackQuery,
    state: FSMContext,
    selection: Selection,
    items: list[StockItem],
) -> None:
    """К списку моделей или фирм. cfg снимает _store_selection внутри _show_next."""
    _drop_card_steps(selection)
    Pipeline(_spec(selection, items)).back(selection)
    await _show_next(target, state, selection, items)


async def _place_config(
    message: Message,
    text: str,
    photo: str | None,
    markup: InlineKeyboardMarkup | None,
    *,
    fresh: bool,
) -> Shown:
    """Новое сообщение или правка текущего. При открытии кадра ещё нет."""
    screen = ConfigScreen()
    if fresh:
        bot = message.bot
        if bot is None:
            raise RuntimeError("Сообщение не привязано к боту")
        return await screen.send(bot, message.chat.id, text, photo, markup)
    return await screen.show(message, text, photo, markup, None)


async def _open_config(
    message: Message,
    state: FSMContext,
    selection: Selection,
    items: list[StockItem],
    *,
    fresh: bool,
) -> None:
    """Первая карточка модели. Нет свободных партий — «Пока нет» без кнопок.

    fresh шлёт новое сообщение, иначе карточка встаёт на текущий экран.
    Версия клавиатуры 1 совпадает с cfg["v"].
    """
    spec = _spec(selection, items)
    fields = list(spec.fields)
    own = _model_stock(items, selection.model_id)
    config = initial(own, fields)
    if config is None:
        await _place_config(message, empty_text(selection.section), None, None, fresh=fresh)
        return
    card = ConfigCard.build(own, fields, config, spec.max_qty)
    markup = configurator_keyboard(card, 1, back=_has_progress(selection))
    shown = await _place_config(message, card.text, card.photo, markup, fresh=fresh)
    await _store_selection(
        state,
        selection,
        cfg={
            **config.to_state(),
            "msg_id": shown.message_id,
            "v": 1,
            "photo": shown.photo,
            "busy": False,
        },
    )


async def _render_config(
    message: Message,
    state: FSMContext,
    data: dict,
    card: ConfigCard,
    config: Config,
    spec: SectionSpec,
) -> None:
    """Правит карточку и поднимает версию. В кнопках уже новый v.

    Какой file_id сейчас в сообщении, помнит cfg: из message.photo Telegram
    возвращает другой id. Потолок раздела уже учтён в card, spec его не пересчитывает.
    """
    cfg = data["cfg"]
    version = cfg["v"] + 1
    selection = _from_state(data)
    markup = configurator_keyboard(
        card,
        version,
        back=selection is not None and _has_progress(selection),
    )
    shown = await ConfigScreen().show(
        message,
        card.text,
        card.photo,
        markup,
        cfg.get("photo"),
    )
    await state.update_data(
        cfg={
            **config.to_state(),
            "msg_id": shown.message_id,
            "v": version,
            "photo": shown.photo,
            "busy": False,
        }
    )


async def _config_guard(callback: CallbackQuery, callback_data: CfgCB, data: dict) -> bool:
    """Колбэк принимается только с сообщения карточки и с её текущей версии.

    Чужое сообщение теряет кнопки. Старая версия — повторный тап, его гасим молча.
    """
    selection = _from_state(data)
    cfg = data.get("cfg")
    if selection is None or not isinstance(cfg, dict) or callback.message is None:
        await callback.answer(_RESTART, show_alert=True)
        return False
    if callback.message.message_id != cfg.get("msg_id"):
        await callback.answer(_STALE, show_alert=True)
        try:
            await callback.message.edit_reply_markup(reply_markup=None)
        except TelegramAPIError:
            pass
        return False
    if callback_data.v != cfg.get("v"):
        await callback.answer()
        return False
    return True


def _value_text(items: list[StockItem], attr_id: int, value_id: int | None) -> str:
    """Текст значения, как на кнопке. Нет в партиях — id."""
    if value_id is None:
        return ""
    for item in items:
        slot = item.values.get(attr_id)
        if slot is not None and slot[0] == value_id:
            return display_name(slot[2], fallback="Базовый")
    return str(value_id)


def _switch_notice(
    changed: tuple[FieldSpec, ...],
    config: Config,
    items: list[StockItem],
) -> str | None:
    """Подсказка, если вместе с нажатым полем подстроились другие. Иначе её нет."""
    if not changed:
        return None
    parts = [
        f"{field.name} {_value_text(items, field.attr_id, config.picked.get(field.attr_id))}"
        for field in changed
    ]
    return ("Такого сочетания нет — подобрали: " + ", ".join(parts))[:_TOAST_LIMIT]


def _qty_hint(action: str, own: list[StockItem], config: Config, max_qty: int | None) -> str:
    """Почему количество не сдвинулось: минимум, остаток или потолок заявки."""
    if action == "dec":
        return _MIN_QTY
    free = sum(item.free for item in matched(own, config))
    if max_qty is None or free < max_qty:
        return f"В наличии только {free} шт"
    return f"В одной заявке — до {max_qty} шт"


def _config_moved(before: Config, after: Config) -> bool:
    """Сверка с остатком поменяла штуки или поля."""
    return before.qty != after.qty or before.picked != after.picked


async def _read_config(callback: CallbackQuery, data: dict) -> Config | None:
    """Комбинация из cfg. Битый снимок — «Начни сначала», колбэк уже не висит."""
    try:
        return Config.from_state(data["cfg"])
    except (TypeError, ValueError):
        await callback.answer(_RESTART, show_alert=True)
        return None


@router.callback_query(CfgCB.filter(F.action == "attr"))
async def config_attr(
    callback: CallbackQuery,
    callback_data: CfgCB,
    state: FSMContext,
    session: AsyncSession,
) -> None:
    """Ставит значение поля. Нет такой связки — ближайшая и короткая подсказка."""
    data = await state.get_data()
    if not await _config_guard(callback, callback_data, data):
        return
    selection = _from_state(data)
    message = callback.message
    if selection is None or message is None:
        return
    config = await _read_config(callback, data)
    if config is None:
        return
    items = await StockLoader().load(session, selection.section)
    spec = _spec(selection, items)
    fields = list(spec.fields)
    own = model_items(items, config.model_id)
    if not own:
        await callback.answer(_MODEL_GONE, show_alert=True)
        await _back_to_list(_ShownCallback(message), state, selection, items)
        return
    switched = switch(
        own,
        fields,
        config,
        callback_data.attr,
        callback_data.value,
        spec.max_qty,
    )
    if switched is None:
        await callback.answer(_GONE, show_alert=True)
        refreshed = refresh(own, fields, config, spec.max_qty)
        if refreshed is None:
            return
        card = ConfigCard.build(own, fields, refreshed.config, spec.max_qty)
        await _render_config(message, state, data, card, refreshed.config, spec)
        return
    card = ConfigCard.build(own, fields, switched.config, spec.max_qty)
    await _render_config(message, state, data, card, switched.config, spec)
    notice = _switch_notice(switched.changed, switched.config, own)
    if notice is None:
        await callback.answer()
        return
    await callback.answer(notice)


@router.callback_query(CfgCB.filter(F.action.in_({"inc", "dec"})))
async def config_qty(
    callback: CallbackQuery,
    callback_data: CfgCB,
    state: FSMContext,
    session: AsyncSession,
) -> None:
    """Плюс или минус после сверки с остатком. Упор в границу карточку не трогает."""
    data = await state.get_data()
    if not await _config_guard(callback, callback_data, data):
        return
    selection = _from_state(data)
    message = callback.message
    if selection is None or message is None:
        return
    config = await _read_config(callback, data)
    if config is None:
        return
    items = await StockLoader().load(session, selection.section)
    spec = _spec(selection, items)
    fields = list(spec.fields)
    own = model_items(items, config.model_id)
    refreshed = refresh(own, fields, config, spec.max_qty)
    if refreshed is None:
        await callback.answer(_MODEL_GONE, show_alert=True)
        return
    delta = 1 if callback_data.action == "inc" else -1
    stepped, stuck = step_qty(own, refreshed.config, delta, spec.max_qty)
    shown_config = refreshed.config if stuck else stepped
    if stuck and not _config_moved(config, refreshed.config):
        await callback.answer(_qty_hint(callback_data.action, own, refreshed.config, spec.max_qty))
        return
    card = ConfigCard.build(own, fields, shown_config, spec.max_qty)
    await _render_config(message, state, data, card, shown_config, spec)
    if stuck:
        await callback.answer(_qty_hint(callback_data.action, own, refreshed.config, spec.max_qty))
        return
    await callback.answer()


@router.callback_query(CfgCB.filter(F.action == "noop"))
async def config_noop(callback: CallbackQuery) -> None:
    """Подпись количества. Нажатие ничего не меняет."""
    await callback.answer()


async def _drop_busy(state: FSMContext) -> None:
    """Снимает «оформляется». Берёт cfg из FSM, чтобы не затереть уже новую карточку."""
    current = await state.get_data()
    current_cfg = current.get("cfg")
    if not isinstance(current_cfg, dict):
        return
    await state.update_data(cfg={**current_cfg, "busy": False})


@router.callback_query(CfgCB.filter(F.action == "buy"))
async def config_buy(
    callback: CallbackQuery,
    callback_data: CfgCB,
    state: FSMContext,
    session: AsyncSession,
) -> None:
    """Бронь с карточки. Покупатель получает ответ раньше, чем персонал."""
    data = await state.get_data()
    if not await _config_guard(callback, callback_data, data):
        return
    cfg = data["cfg"]
    if cfg["busy"]:
        await callback.answer(_RESERVING, show_alert=True)
        return
    selection = _from_state(data)
    message = callback.message
    if selection is None or message is None:
        return
    # До запроса в базу: повторный тап видит busy и не пишет вторую бронь.
    await state.update_data(cfg={**cfg, "busy": True})
    try:
        config = Config.from_state(cfg)
        items = await StockLoader().load(session, selection.section)
        spec = _spec(selection, items)
        fields = list(spec.fields)
        own = model_items(items, config.model_id)
        sw = refresh(own, fields, config, spec.max_qty)
        if sw is None or sw.changed or sw.config.qty != config.qty:
            if sw is None:
                # Свободных партий модели нет: карточку собрать не из чего.
                await _drop_busy(state)
            else:
                refreshed = ConfigCard.build(own, fields, sw.config, spec.max_qty)
                await _render_config(message, state, data, refreshed, sw.config, spec)
            await callback.answer(_CHANGED, show_alert=True)
            return
        card = ConfigCard.build(own, fields, config, spec.max_qty)
        selection_full = Selection(
            section=selection.section,
            category_id=selection.category_id,
            brand_id=selection.brand_id,
            model_id=config.model_id,
            picked=list(config.picked.items()),
            qty=config.qty,
        )
        service = ReservationService(session)
        customer = await service.customer_for(callback.from_user)
        created = [] if customer is None else await service.reserve(selection_full, customer)
    except Exception:
        await _drop_busy(state)
        raise
    if customer is None or not created:
        await session.commit()
        items = await StockLoader().load(session, selection.section)
        spec = _spec(selection, items)
        fields = list(spec.fields)
        own = model_items(items, config.model_id)
        sw = refresh(own, fields, config, spec.max_qty)
        limit_now = 0
        if sw is None:
            await _drop_busy(state)
        else:
            refreshed = ConfigCard.build(own, fields, sw.config, spec.max_qty)
            limit_now = refreshed.limit
            await _render_config(message, state, data, refreshed, sw.config, spec)
        notice = _CANNOT_RESERVE
        if limit_now > 0:
            notice = f"{_CANNOT_RESERVE} Сейчас можно взять {limit_now} шт"
        await callback.answer(notice, show_alert=True)
        return
    code = order_code(int(created[0].order_no))
    await session.commit()
    await state.clear()
    await _ignore_telegram(callback.answer())
    await _ignore_telegram(
        _edit_html(
            callback,
            CheckoutText.accepted_caption(card.summary.splitlines(), code),
            None,
        )
    )
    await _ignore_telegram(
        callback.message.answer(CheckoutText.template(code), parse_mode="HTML")
    )
    if await _ignore_telegram(
        _notify_staff(
            callback.bot,
            session,
            created,
            card.summary,
            card.photo,
            customer,
            code,
        )
    ):
        await session.commit()


@router.callback_query(CfgCB.filter(F.action == "back"))
async def config_back(
    callback: CallbackQuery,
    callback_data: CfgCB,
    state: FSMContext,
    session: AsyncSession,
) -> None:
    """С карточки к последнему ручному вопросу. Поля карточки в выборе не остаются."""
    data = await state.get_data()
    if not await _config_guard(callback, callback_data, data):
        return
    selection = _from_state(data)
    if selection is None:
        return
    items = await StockLoader().load(session, selection.section)
    await _back_to_list(callback, state, selection, items)
