"""Кабинет владельца: админы и импорт каталога из таблицы."""

import asyncio

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message, MessageOriginUser, User
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from config import settings
from db.shop_models import ShopAdmin, ShopCity
from keyboards.callbacks import OwnerCB
from keyboards.menu import BTN_CABINET
from keyboards.owner import (
    admins_keyboard,
    cabinet_menu,
    import_confirm_keyboard,
    import_sections_keyboard,
)
from repositories.admins import AdminRepository
from repositories.catalog_writer import CatalogWriter
from services.import_schema import AccessoriesSchema, GearSchema, SticksSchema
from services.sheet_import import ImportPreview, SheetImporter
from states.owner import AddAdmin, SheetImport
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

# extra кнопки совпадает с ключом: схема, поле gid в настройках, подпись в отчёте.
_SECTIONS = {
    "sticks": (SticksSchema, "sheet_gid_sticks", "Клюшки"),
    "gear": (GearSchema, "sheet_gid_gear", "Форма"),
    "accessories": (AccessoriesSchema, "sheet_gid_accessories", "Аксессуары"),
}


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
