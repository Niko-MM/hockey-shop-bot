"""Кабинет владельца: админы, импорт каталога, категории и фото моделей."""

import asyncio

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message, MessageOriginUser, User
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from config import settings
from db.shop_models import Brand, Category, ModelColorPhoto, ProductModel, ShopAdmin, ShopCity
from keyboards.callbacks import OwnerCB
from keyboards.menu import BTN_CABINET
from keyboards.owner import (
    admins_keyboard,
    cabinet_menu,
    categories_keyboard,
    category_card_keyboard,
    category_delete_keyboard,
    category_reset_keyboard,
    import_confirm_keyboard,
    import_sections_keyboard,
    photo_actions_keyboard,
    photo_categories_keyboard,
    photo_colors_keyboard,
    photo_models_keyboard,
)
from repositories.admins import AdminRepository
from repositories.catalog_admin import (
    CatalogAdmin,
    CategoryCard,
    CategoryInUseError,
    CategoryProtectedError,
    CategoryView,
)
from repositories.catalog_writer import CatalogWriter
from services.import_schema import AccessoriesSchema, GearSchema, SticksSchema
from services.sheet_import import ImportPreview, SheetImporter
from states.owner import AddAdmin, AttachPhoto, SheetImport
from utils.access import IsOwner
from utils.sheet import fetch_csv

router = Router()
_is_owner = IsOwner()
router.message.filter(_is_owner)
router.callback_query.filter(_is_owner)

_MAX_TELEGRAM_ID = 2**63 - 1
_ASK_ADMIN = "Пришли числовой ID или перешли сообщение будущего админа."
_SHEET_NOT_CONFIGURED = "Лист не настроен в .env"
_ERROR_LIMIT = 10
_CATEGORY_LEGEND = (
    "🟢 видна · ⚪️ скрыта · ⚫️ видна, но без остатка — покупатель её не увидит"
)
_CATEGORY_NOTE = (
    "Скрыть — товары, брони и история остаются, покупатель перестаёт видеть категорию; "
    "вернуть — одной кнопкой. Удалить — стирает модели, остатки и фото навсегда; "
    "можно только если по категории не было броней."
)
_STICKS_HIDE_WARNING = "Покупатель увидит «Клюшки. Пока нет»."

# extra кнопки совпадает с ключом: схема, поле gid в настройках, подпись в отчёте.
_SECTIONS = {
    "sticks": (SticksSchema, "sheet_gid_sticks", "Клюшки"),
    "gear": (GearSchema, "sheet_gid_gear", "Форма"),
    "accessories": (AccessoriesSchema, "sheet_gid_accessories", "Аксессуары"),
}
_SECTION_ORDER = {key: index for index, key in enumerate(_SECTIONS)}


def _admin_label(admin: ShopAdmin) -> str:
    if admin.username:
        return f"{admin.name} (@{admin.username})"
    return f"{admin.name} · {admin.telegram_id}"


async def _admins_view(session: AsyncSession) -> tuple[str, InlineKeyboardMarkup]:
    admins = await AdminRepository(session).list()
    rows = [(admin.telegram_id, _admin_label(admin)) for admin in admins]
    text = "Админы" if rows else "Админов пока нет."
    return text, admins_keyboard(rows)


def _forwarded_user(message: Message) -> User | None:
    if message.forward_from is not None:
        return message.forward_from
    origin = message.forward_origin
    if isinstance(origin, MessageOriginUser):
        return origin.sender_user
    return None


def _person_from_message(message: Message) -> tuple[int, str, str | None] | None:
    forwarded = _forwarded_user(message)
    if forwarded is not None:
        name = forwarded.full_name.strip() or str(forwarded.id)
        return forwarded.id, name[:200], forwarded.username or None
    raw = (message.text or "").strip()
    if not raw.isdigit():
        return None
    telegram_id = int(raw)
    if telegram_id <= 0 or telegram_id > _MAX_TELEGRAM_ID:
        return None
    return telegram_id, str(telegram_id), None


def _sheet_gid(section: str) -> str | None:
    """gid листа из настроек. None — такого раздела нет."""
    spec = _SECTIONS.get(section)
    if spec is None:
        return None
    return str(getattr(settings, spec[1]) or "").strip()


def _sheet_ready(section: str) -> str | None:
    """gid, если в .env есть ссылка на таблицу и gid этого листа."""
    gid = _sheet_gid(section)
    if gid is None or not gid or not settings.catalog_sheet_url.strip():
        return None
    return gid


async def _catalog_city(session: AsyncSession) -> ShopCity | None:
    """Склад сейчас один. Берём первую точку продажи."""
    return await session.scalar(select(ShopCity).order_by(ShopCity.id).limit(1))


def _import_report(title: str, preview: ImportPreview, *, applied: bool) -> str:
    zero = "Обнулено" if applied else "Обнулится"
    lines = [
        title,
        "",
        f"Новых: {preview.created_count}",
        f"Обновлено: {preview.updated_count}",
        f"{zero}: {preview.zeroed_count}",
    ]
    if preview.errors:
        lines.append("")
        lines.append("Ошибки:")
        for error in preview.errors[:_ERROR_LIMIT]:
            if error.row_num > 0:
                lines.append(f"строка {error.row_num}: {error.message}")
            else:
                lines.append(error.message)
        hidden = len(preview.errors) - _ERROR_LIMIT
        if hidden > 0:
            lines.append(f"ещё {hidden}")
    text = "\n".join(lines)
    if len(text) <= 4000:
        return text
    return text[:3999] + "…"


async def _show_text(
    message: Message,
    text: str,
    markup: InlineKeyboardMarkup,
    *,
    edit: bool,
) -> None:
    if not edit:
        await message.answer(text, reply_markup=markup)
        return
    try:
        await message.edit_text(text, reply_markup=markup)
    except TelegramBadRequest as exc:
        if "message is not modified" in str(exc).lower():
            return
        await message.answer(text, reply_markup=markup)


def _section_title(section: str) -> str:
    spec = _SECTIONS.get(section)
    if spec is None:
        return section or "Каталог"
    return spec[2]


def _category_line(row: CategoryView) -> str:
    if row.is_hidden:
        return f"⚪️ {row.name} · скрыта"
    if row.free_count > 0:
        return f"🟢 {row.name} · {row.free_count} шт"
    return f"⚫️ {row.name} · пусто"


def _categories_text(rows: list[CategoryView]) -> str:
    if not rows:
        return "Категорий пока нет."
    ordered = sorted(rows, key=lambda row: _SECTION_ORDER.get(row.section, len(_SECTION_ORDER)))
    lines = ["Категории", "", _CATEGORY_LEGEND, ""]
    current = None
    for row in ordered:
        if row.section != current:
            if current is not None:
                lines.append("")
            current = row.section
            lines.append(_section_title(row.section))
        lines.append(_category_line(row))
    lines.append("")
    lines.append("Нажмите на категорию")
    return "\n".join(lines)


def _visibility(card: CategoryCard) -> str:
    if card.is_hidden:
        return "⚪️ скрыта"
    if card.free_count > 0:
        return "🟢 видна"
    return "⚫️ видна, но без остатка"


def _card_text(card: CategoryCard) -> str:
    lines = [
        card.name,
        _visibility(card),
        f"Раздел: {_section_title(card.section)}",
        "",
        f"Моделей: {card.model_count}, из них с фото: {card.models_with_photo}",
        f"Вариантов: {card.variant_count}",
        f"Свободно: {card.free_count}",
        f"В бронях: {card.held_count}",
        f"Броней всего: {card.reservation_count}, продано: {card.sold_count}",
        "",
        _CATEGORY_NOTE,
    ]
    if card.name == "Клюшки":
        lines.extend(["", _STICKS_HIDE_WARNING])
    if card.delete_block:
        lines.extend(["", f"Удалить нельзя: {card.delete_block}"])
    return "\n".join(lines)


def _delete_text(card: CategoryCard) -> str:
    return "\n".join(
        [
            f"Удалить «{card.name}» навсегда?",
            "",
            "Пропадёт:",
            f"моделей: {card.model_count}",
            f"вариантов: {card.variant_count}",
            f"штук: {card.free_count + card.held_count}",
            f"фото: {card.models_with_photo}",
        ]
    )


def _reset_text(card: CategoryCard) -> str:
    return "\n".join(
        [
            f"Обнулить свободный остаток «{card.name}»?",
            f"Обнулится: {card.free_count} шт.",
            f"В бронях останется: {card.held_count} шт.",
        ]
    )


async def _categories_view(session: AsyncSession) -> tuple[str, InlineKeyboardMarkup]:
    rows = await CatalogAdmin(session).categories()
    return _categories_text(rows), categories_keyboard(rows)


def _card_view(card: CategoryCard) -> tuple[str, InlineKeyboardMarkup]:
    return _card_text(card), category_card_keyboard(card)


async def _photo_categories_view(session: AsyncSession) -> tuple[str, InlineKeyboardMarkup]:
    rows = await CatalogAdmin(session).categories()
    labels = [(row.id, f"{row.name} · скрыта" if row.is_hidden else row.name) for row in rows]
    text = "Выбери категорию." if rows else "Категорий пока нет."
    return text, photo_categories_keyboard(labels)


async def _models_view(
    session: AsyncSession,
    category_id: int,
) -> tuple[str, InlineKeyboardMarkup] | None:
    category = await session.get(Category, category_id)
    if category is None:
        return None
    models = await CatalogAdmin(session).models(category_id)
    if models:
        text = category.name
    else:
        text = f"В «{category.name}» нет моделей."
    return text, photo_models_keyboard(models)


async def _model_title(session: AsyncSession, model: ProductModel) -> str:
    brand = await session.get(Brand, model.brand_id)
    if brand is None:
        return model.name
    return f"{brand.name} {model.name}"


def _value_id(extra: str) -> int:
    try:
        parsed = int(extra)
    except ValueError:
        return 0
    return parsed if parsed > 0 else 0


async def _color_file_id(session: AsyncSession, model_id: int, value_id: int) -> str | None:
    return await session.scalar(
        select(ModelColorPhoto.file_id).where(
            ModelColorPhoto.model_id == model_id,
            ModelColorPhoto.value_id == value_id,
        )
    )


async def _bound_caption(session: AsyncSession, model: ProductModel, value_id: int) -> str | None:
    title = await _model_title(session, model)
    if value_id <= 0:
        return title
    colors = await CatalogAdmin(session).colors(model.id)
    color = next((item for item in colors if item.value_id == value_id), None)
    if color is None:
        return None
    return f"{title} · {color.value}"


async def _remember_photo(state: FSMContext, model_id: int, value_id: int) -> None:
    await state.set_state(AttachPhoto.photo)
    await state.update_data(model_id=model_id, value_id=value_id)


async def _ask_model_photo(
    message: Message,
    state: FSMContext,
    model_id: int,
    value_id: int,
    *,
    replace: bool,
) -> None:
    await _remember_photo(state, model_id, value_id)
    text = "Пришли новый снимок." if replace else "Пришли снимок."
    await message.answer(text)


async def _open_photo_slot(
    callback: CallbackQuery,
    state: FSMContext,
    session: AsyncSession,
    model: ProductModel,
    value_id: int,
) -> None:
    message = callback.message
    caption = await _bound_caption(session, model, value_id)
    if caption is None:
        await callback.answer("Этого цвета уже нет.", show_alert=True)
        return
    if value_id == 0:
        file_id = model.photo_file_id
    else:
        file_id = await _color_file_id(session, model.id, value_id)
    if not file_id:
        if not isinstance(message, Message):
            await _remember_photo(state, model.id, value_id)
            await callback.answer("Пришли снимок.", show_alert=True)
            return
        await callback.answer()
        await _ask_model_photo(message, state, model.id, value_id, replace=False)
        return
    await state.clear()
    if not isinstance(message, Message):
        await callback.answer()
        return
    await callback.answer()
    markup = photo_actions_keyboard(model.id, model.category_id, value_id)
    try:
        await message.answer_photo(file_id, caption=caption, reply_markup=markup)
    except TelegramBadRequest:
        await message.answer(f"Снимок не открылся.\n{caption}", reply_markup=markup)


@router.message(F.text == BTN_CABINET)
async def open_cabinet(message: Message, state: FSMContext) -> None:
    await state.clear()
    await message.answer("Кабинет", reply_markup=cabinet_menu())


@router.callback_query(OwnerCB.filter(F.action == "menu"))
async def back_to_cabinet(callback: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await callback.answer()
    message = callback.message
    if isinstance(message, Message):
        await _show_text(message, "Кабинет", cabinet_menu(), edit=True)


@router.callback_query(OwnerCB.filter(F.action == "admins"))
async def show_admins(
    callback: CallbackQuery,
    state: FSMContext,
    session: AsyncSession,
) -> None:
    await state.clear()
    await callback.answer()
    message = callback.message
    if not isinstance(message, Message):
        return
    text, markup = await _admins_view(session)
    await _show_text(message, text, markup, edit=True)


@router.callback_query(OwnerCB.filter(F.action == "adm_add"))
async def ask_new_admin(callback: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(AddAdmin.waiting)
    message = callback.message
    if isinstance(message, Message):
        await callback.answer()
        await message.answer(_ASK_ADMIN)
        return
    await callback.answer(_ASK_ADMIN, show_alert=True)


@router.message(AddAdmin.waiting)
async def save_new_admin(
    message: Message,
    state: FSMContext,
    session: AsyncSession,
    bot: Bot,
) -> None:
    actor = message.from_user
    if actor is None:
        return
    if _forwarded_user(message) is None and message.forward_origin is not None:
        await message.answer("Автор пересланного сообщения скрыт. Пришли числовой ID.")
        return
    person = _person_from_message(message)
    if person is None:
        await message.answer("Нужен числовой ID или пересланное сообщение.")
        return
    telegram_id, name, username = person
    if _forwarded_user(message) is None:
        try:
            chat = await bot.get_chat(telegram_id)
        except (TelegramBadRequest, TelegramForbiddenError):
            pass
        else:
            name = (chat.full_name or "").strip()[:200] or str(telegram_id)
            username = chat.username or None
    if settings.is_owner(telegram_id):
        await message.answer("Это ID владельца. Пришли ID другого человека.")
        return
    already = await AdminRepository(session).add(telegram_id, name, username, actor.id)
    await state.clear()
    text, markup = await _admins_view(session)
    status = "Этот ID уже в списке админов." if already else "Админ добавлен."
    await message.answer(f"{status}\n\n{text}", reply_markup=markup)


@router.callback_query(OwnerCB.filter(F.action.in_({"adm_del", "del_admin"})))
async def delete_admin(
    callback: CallbackQuery,
    callback_data: OwnerCB,
    state: FSMContext,
    session: AsyncSession,
) -> None:
    telegram_id = callback_data.item_id
    if settings.is_owner(telegram_id):
        await callback.answer("Владельца удалить нельзя.", show_alert=True)
        return
    await state.clear()
    removed = await AdminRepository(session).remove(telegram_id)
    await callback.answer("Удалил" if removed else "Этого админа уже нет")
    message = callback.message
    if not isinstance(message, Message):
        return
    text, markup = await _admins_view(session)
    await _show_text(message, text, markup, edit=True)


@router.callback_query(OwnerCB.filter(F.action == "import"))
async def open_import(callback: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await callback.answer()
    message = callback.message
    if isinstance(message, Message):
        await _show_text(message, "Импорт", import_sections_keyboard(), edit=True)


@router.callback_query(OwnerCB.filter(F.action == "sheet"))
async def preview_sheet(
    callback: CallbackQuery,
    callback_data: OwnerCB,
    state: FSMContext,
    session: AsyncSession,
) -> None:
    section = callback_data.extra
    if section not in _SECTIONS:
        await callback.answer()
        return
    gid = _sheet_ready(section)
    if gid is None:
        await callback.answer(_SHEET_NOT_CONFIGURED, show_alert=True)
        return
    city = await _catalog_city(session)
    if city is None:
        await callback.answer("В базе нет города.", show_alert=True)
        return
    await state.clear()
    await callback.answer()
    message = callback.message
    if not isinstance(message, Message):
        return
    try:
        csv_text = await asyncio.to_thread(fetch_csv, settings.catalog_sheet_url, gid)
    except ValueError as exc:
        await _show_text(message, str(exc), import_sections_keyboard(), edit=True)
        return
    schema_cls, _gid_attr, title = _SECTIONS[section]
    preview = await SheetImporter(schema_cls(gid), CatalogWriter(session, city)).preview(csv_text)
    await state.set_state(SheetImport.confirm)
    await state.update_data(section=section, csv_text=csv_text)
    text = _import_report(f"Превью · {title}", preview, applied=False)
    await _show_text(message, text, import_confirm_keyboard(), edit=True)


@router.callback_query(SheetImport.confirm, OwnerCB.filter(F.action == "apply"))
async def apply_sheet(
    callback: CallbackQuery,
    state: FSMContext,
    session: AsyncSession,
) -> None:
    data = await state.get_data()
    section = data.get("section")
    csv_text = data.get("csv_text")
    saved = isinstance(section, str) and section in _SECTIONS and isinstance(csv_text, str) and bool(csv_text)
    if not saved:
        await state.clear()
        await callback.answer("Сначала выбери лист.", show_alert=True)
        message = callback.message
        if isinstance(message, Message):
            await _show_text(message, "Импорт", import_sections_keyboard(), edit=True)
        return
    gid = _sheet_ready(section)
    if gid is None:
        await state.clear()
        await callback.answer(_SHEET_NOT_CONFIGURED, show_alert=True)
        return
    city = await _catalog_city(session)
    if city is None:
        await state.clear()
        await callback.answer("В базе нет города.", show_alert=True)
        return
    await callback.answer()
    schema_cls, _gid_attr, title = _SECTIONS[section]
    result = await SheetImporter(schema_cls(gid), CatalogWriter(session, city)).apply(csv_text)
    await state.clear()
    message = callback.message
    if not isinstance(message, Message):
        return
    text = _import_report(f"Готово · {title}", result, applied=True)
    await _show_text(message, text, cabinet_menu(), edit=True)


@router.callback_query(OwnerCB.filter(F.action == "apply"))
async def apply_without_preview(callback: CallbackQuery) -> None:
    await callback.answer("Сначала посмотри превью листа.", show_alert=True)


@router.callback_query(OwnerCB.filter(F.action == "categories"))
async def show_categories(
    callback: CallbackQuery,
    state: FSMContext,
    session: AsyncSession,
) -> None:
    await state.clear()
    await callback.answer()
    message = callback.message
    if not isinstance(message, Message):
        return
    text, markup = await _categories_view(session)
    await _show_text(message, text, markup, edit=True)


@router.callback_query(OwnerCB.filter(F.action == "cat"))
async def show_category(
    callback: CallbackQuery,
    callback_data: OwnerCB,
    state: FSMContext,
    session: AsyncSession,
) -> None:
    await state.clear()
    message = callback.message
    card = await CatalogAdmin(session).category_card(callback_data.item_id)
    if card is None:
        await callback.answer("Этой категории уже нет.", show_alert=True)
        if isinstance(message, Message):
            text, markup = await _categories_view(session)
            await _show_text(message, text, markup, edit=True)
        return
    await callback.answer()
    if not isinstance(message, Message):
        return
    text, markup = _card_view(card)
    await _show_text(message, text, markup, edit=True)


@router.callback_query(OwnerCB.filter(F.action.in_({"cat_hide", "cat_show"})))
async def toggle_category(
    callback: CallbackQuery,
    callback_data: OwnerCB,
    state: FSMContext,
    session: AsyncSession,
) -> None:
    await state.clear()
    hidden = callback_data.action == "cat_hide"
    admin = CatalogAdmin(session)
    await admin.set_hidden(callback_data.item_id, hidden)
    card = await admin.category_card(callback_data.item_id)
    message = callback.message
    if card is None:
        await callback.answer("Этой категории уже нет.", show_alert=True)
        if isinstance(message, Message):
            text, markup = await _categories_view(session)
            await _show_text(message, text, markup, edit=True)
        return
    if hidden and card.name == "Клюшки":
        await callback.answer(_STICKS_HIDE_WARNING, show_alert=True)
    else:
        await callback.answer("Скрыл" if hidden else "Показал")
    if not isinstance(message, Message):
        return
    text, markup = _card_view(card)
    await _show_text(message, text, markup, edit=True)


@router.callback_query(OwnerCB.filter(F.action == "cat_del"))
async def ask_delete_category(
    callback: CallbackQuery,
    callback_data: OwnerCB,
    state: FSMContext,
    session: AsyncSession,
) -> None:
    await state.clear()
    message = callback.message
    card = await CatalogAdmin(session).category_card(callback_data.item_id)
    if card is None:
        await callback.answer("Этой категории уже нет.", show_alert=True)
        if isinstance(message, Message):
            text, markup = await _categories_view(session)
            await _show_text(message, text, markup, edit=True)
        return
    if not card.can_delete:
        if not isinstance(message, Message):
            await callback.answer(card.delete_block or "Удалить нельзя.", show_alert=True)
            return
        await callback.answer()
        text, markup = _card_view(card)
        await _show_text(message, text, markup, edit=True)
        return
    if not isinstance(message, Message):
        await callback.answer(_delete_text(card), show_alert=True)
        return
    await callback.answer()
    await _show_text(message, _delete_text(card), category_delete_keyboard(card.id), edit=True)


@router.callback_query(OwnerCB.filter(F.action == "cat_ok"))
async def confirm_delete_category(
    callback: CallbackQuery,
    callback_data: OwnerCB,
    state: FSMContext,
    session: AsyncSession,
) -> None:
    await state.clear()
    message = callback.message
    try:
        await CatalogAdmin(session).delete_category(callback_data.item_id)
    except (CategoryInUseError, CategoryProtectedError) as exc:
        if not isinstance(message, Message):
            await callback.answer(str(exc), show_alert=True)
            return
        await callback.answer()
        card = await CatalogAdmin(session).category_card(callback_data.item_id)
        if card is None:
            text, markup = await _categories_view(session)
            await _show_text(message, f"{exc}\n\n{text}", markup, edit=True)
            return
        text, markup = _card_view(card)
        await _show_text(message, f"{exc}\n\n{text}", markup, edit=True)
        return
    await callback.answer("Удалил")
    if not isinstance(message, Message):
        return
    text, markup = await _categories_view(session)
    await _show_text(message, text, markup, edit=True)


@router.callback_query(OwnerCB.filter(F.action == "cat_zero"))
async def ask_reset_category(
    callback: CallbackQuery,
    callback_data: OwnerCB,
    state: FSMContext,
    session: AsyncSession,
) -> None:
    await state.clear()
    message = callback.message
    card = await CatalogAdmin(session).category_card(callback_data.item_id)
    if card is None:
        await callback.answer("Этой категории уже нет.", show_alert=True)
        if isinstance(message, Message):
            text, markup = await _categories_view(session)
            await _show_text(message, text, markup, edit=True)
        return
    if card.free_count == 0:
        await callback.answer("Свободных остатков нет", show_alert=True)
        if isinstance(message, Message):
            text, markup = _card_view(card)
            await _show_text(message, text, markup, edit=True)
        return
    if not isinstance(message, Message):
        await callback.answer(_reset_text(card), show_alert=True)
        return
    await callback.answer()
    await _show_text(message, _reset_text(card), category_reset_keyboard(card.id), edit=True)


@router.callback_query(OwnerCB.filter(F.action == "cat_zero_ok"))
async def confirm_reset_category(
    callback: CallbackQuery,
    callback_data: OwnerCB,
    state: FSMContext,
    session: AsyncSession,
) -> None:
    await state.clear()
    n = await CatalogAdmin(session).reset_stock(callback_data.item_id)
    await callback.answer(f"Обнулено {n} шт", show_alert=True)
    message = callback.message
    if not isinstance(message, Message):
        return
    card = await CatalogAdmin(session).category_card(callback_data.item_id)
    if card is None:
        text, markup = await _categories_view(session)
        await _show_text(message, text, markup, edit=True)
        return
    text, markup = _card_view(card)
    await _show_text(message, text, markup, edit=True)


@router.callback_query(OwnerCB.filter(F.action == "photos"))
async def open_photos(
    callback: CallbackQuery,
    callback_data: OwnerCB,
    state: FSMContext,
    session: AsyncSession,
) -> None:
    await state.clear()
    await callback.answer()
    message = callback.message
    if not isinstance(message, Message):
        return
    if callback_data.item_id:
        view = await _models_view(session, callback_data.item_id)
        if view is None:
            text, markup = await _photo_categories_view(session)
            await _show_text(message, f"Этой категории уже нет.\n\n{text}", markup, edit=True)
            return
        text, markup = view
        await _show_text(message, text, markup, edit=True)
        return
    text, markup = await _photo_categories_view(session)
    await _show_text(message, text, markup, edit=True)


@router.callback_query(OwnerCB.filter(F.action == "photo"))
async def open_model_photo(
    callback: CallbackQuery,
    callback_data: OwnerCB,
    state: FSMContext,
    session: AsyncSession,
) -> None:
    message = callback.message
    model = await session.get(ProductModel, callback_data.item_id)
    if model is None:
        await state.clear()
        await callback.answer("Этой модели уже нет.", show_alert=True)
        if isinstance(message, Message):
            text, markup = await _photo_categories_view(session)
            await _show_text(message, text, markup, edit=True)
        return
    if not callback_data.extra:
        colors = await CatalogAdmin(session).colors(model.id)
        if len(colors) >= 2:
            await state.clear()
            if not isinstance(message, Message):
                await callback.answer()
                return
            await callback.answer()
            title = await _model_title(session, model)
            markup = photo_colors_keyboard(model.id, colors, model.category_id)
            await _show_text(message, title, markup, edit=True)
            return
    await _open_photo_slot(callback, state, session, model, _value_id(callback_data.extra))


@router.callback_query(OwnerCB.filter(F.action == "photo_new"))
async def ask_replace_photo(
    callback: CallbackQuery,
    callback_data: OwnerCB,
    state: FSMContext,
) -> None:
    if callback_data.item_id <= 0:
        await callback.answer("Сначала выбери модель.", show_alert=True)
        return
    value_id = _value_id(callback_data.extra)
    message = callback.message
    if not isinstance(message, Message):
        await _remember_photo(state, callback_data.item_id, value_id)
        await callback.answer("Пришли новый снимок.", show_alert=True)
        return
    await callback.answer()
    await _ask_model_photo(message, state, callback_data.item_id, value_id, replace=True)


@router.callback_query(OwnerCB.filter(F.action == "photo_clear"))
async def clear_model_photo(
    callback: CallbackQuery,
    callback_data: OwnerCB,
    state: FSMContext,
    session: AsyncSession,
) -> None:
    await state.clear()
    message = callback.message
    model = await session.get(ProductModel, callback_data.item_id)
    if model is None:
        await callback.answer("Этой модели уже нет.", show_alert=True)
        return
    category_id = model.category_id
    value_id = _value_id(callback_data.extra)
    admin = CatalogAdmin(session)
    if value_id:
        await admin.clear_color_photo(model.id, value_id)
    else:
        await admin.clear_photo(model.id)
    view = await _models_view(session, category_id)
    if view is None:
        text, markup = await _photo_categories_view(session)
    else:
        text, markup = view
    await callback.answer("Фото убрано")
    if not isinstance(message, Message):
        return
    try:
        await message.delete()
    except TelegramBadRequest:
        pass
    await message.answer(f"Фото убрано.\n\n{text}", reply_markup=markup)


@router.message(AttachPhoto.photo, F.photo)
async def save_model_photo(
    message: Message,
    state: FSMContext,
    session: AsyncSession,
) -> None:
    data = await state.get_data()
    model_id = data.get("model_id")
    raw_value = data.get("value_id", 0)
    value_id = raw_value if isinstance(raw_value, int) and raw_value > 0 else 0
    if not isinstance(model_id, int) or model_id <= 0:
        await state.clear()
        await message.answer("Сначала выбери модель.", reply_markup=cabinet_menu())
        return
    model = await session.get(ProductModel, model_id)
    if model is None:
        await state.clear()
        await message.answer("Этой модели уже нет.", reply_markup=cabinet_menu())
        return
    caption_title = await _bound_caption(session, model, value_id)
    if caption_title is None:
        await state.clear()
        await message.answer("Этого цвета уже нет.", reply_markup=cabinet_menu())
        return
    file_id = message.photo[-1].file_id
    admin = CatalogAdmin(session)
    if value_id:
        await admin.set_color_photo(model.id, value_id, file_id)
    else:
        await admin.set_photo(model.id, file_id)
    await state.clear()
    caption = f"Фото привязано.\n{caption_title}"
    markup = photo_actions_keyboard(model.id, model.category_id, value_id)
    try:
        await message.answer_photo(file_id, caption=caption, reply_markup=markup)
    except TelegramBadRequest:
        await message.answer(caption, reply_markup=markup)


@router.message(AttachPhoto.photo)
async def photo_required(message: Message) -> None:
    await message.answer("Пришли снимок.")
