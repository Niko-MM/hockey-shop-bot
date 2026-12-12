"""Инлайн-клавиатуры кабинета владельца. Все колбэки — OwnerCB.

action:
menu — «« Кабинет»;
cabinet — «« Кабинет» с экрана статистики;
admins, import, categories — пункты кабинета;
stats (item_id = 7 | 30 | 0) — период статистики; 0 — всё время;
adm_del (item_id = telegram_id), adm_add — админы;
sheet (extra = sticks | gear | accessories) — лист импорта;
apply — применить импорт;
imp_list — последние импорты, «Отменить импорт»;
imp_pick (item_id = id записи) — карточка импорта перед откатом;
imp_yes (item_id = id записи) — подтвердить откат;
noop — уже отменённый импорт, нажатие ничего не делает;
cat (item_id = id категории) — карточка категории;
cat_hide, cat_show — видимость категории;
cat_zero — спросить обнуление, cat_zero_ok — обнулить (item_id = id категории);
cat_del — спросить удаление, cat_ok — удалить (item_id = id категории);
photos с item_id — модели этой категории;
photo (item_id = id модели; extra = value_id цвета, 0 — общее фото) — снимок;
photo_new — добавить фото, photo_done — закончить приём;
photo_clear — очистить все фото (extra = value_id, 0 — общее).
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timezone

from aiogram.types import InlineKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder

from config import settings
from db.shop_models import ImportHistory
from keyboards.callbacks import OwnerCB
from repositories.catalog_admin import CategoryCard, CategoryView, ColorView, ModelView

_BACK = "« Кабинет"
_BUTTON_LIMIT = 64

# extra листа совпадает с Category.section.
_SHEETS = (
    ("sticks", "Клюшки"),
    ("gear", "Форма"),
    ("accessories", "Аксессуары"),
)
_SECTION_ORDER = {key: index for index, (key, _title) in enumerate(_SHEETS)}


def _clip(text: str) -> str:
    """Текст кнопки Telegram — не длиннее 64 символов."""
    label = text.strip() or "—"
    if len(label) <= _BUTTON_LIMIT:
        return label
    return label[: _BUTTON_LIMIT - 1] + "…"


def _back(builder: InlineKeyboardBuilder) -> None:
    builder.button(text=_BACK, callback_data=OwnerCB(action="menu").pack())


def cabinet_menu() -> InlineKeyboardMarkup:
    """Корень кабинета: админы, импорт, категории, статистика."""
    builder = InlineKeyboardBuilder()
    builder.button(text="Админы", callback_data=OwnerCB(action="admins").pack())
    builder.button(text="Импорт", callback_data=OwnerCB(action="import").pack())
    builder.button(text="Категории", callback_data=OwnerCB(action="categories").pack())
    builder.button(
        text="📊 Статистика",
        callback_data=OwnerCB(action="stats", item_id=30).pack(),
    )
    builder.adjust(1)
    return builder.as_markup()


def stats_keyboard(active_days: int) -> InlineKeyboardMarkup:
    """Период статистики. Выбранный пункт отмечен точками, снизу — кабинет."""
    builder = InlineKeyboardBuilder()
    periods = (
        (7, "7 дней"),
        (30, "30 дней"),
        (0, "Всё время"),
    )
    for days, title in periods:
        label = f"· {title} ·" if days == active_days else title
        builder.button(
            text=label,
            callback_data=OwnerCB(action="stats", item_id=days).pack(),
        )
    builder.button(text=_BACK, callback_data=OwnerCB(action="cabinet").pack())
    builder.adjust(3, 1)
    return builder.as_markup()


def admins_keyboard(rows: Sequence[tuple[int, str]]) -> InlineKeyboardMarkup:
    """Строка — (telegram_id, подпись). У каждой подписи кнопка «Удалить»."""
    builder = InlineKeyboardBuilder()
    for telegram_id, label in rows:
        builder.button(
            text=_clip(label),
            callback_data=OwnerCB(action="admins", item_id=telegram_id).pack(),
        )
        builder.button(
            text="Удалить",
            callback_data=OwnerCB(action="adm_del", item_id=telegram_id).pack(),
        )
    builder.button(text="Добавить админа", callback_data=OwnerCB(action="adm_add").pack())
    _back(builder)
    builder.adjust(*([2] * len(rows)), 1, 1)
    return builder.as_markup()


def import_sections_keyboard() -> InlineKeyboardMarkup:
    """Прямой выбор листа: импорт всегда поступление, без экрана режима. Ключ листа — в OwnerCB.extra."""
    builder = InlineKeyboardBuilder()
    for key, title in _SHEETS:
        builder.button(
            text=title,
            callback_data=OwnerCB(action="sheet", extra=key).pack(),
        )
    builder.button(
        text="↩️ Отменить импорт",
        callback_data=OwnerCB(action="imp_list").pack(),
    )
    _back(builder)
    builder.adjust(1)
    return builder.as_markup()


def import_confirm_keyboard() -> InlineKeyboardMarkup:
    """«Подтвердить» применяет импорт, «Отменить» возвращает к выбору листа."""
    builder = InlineKeyboardBuilder()
    builder.button(text="❌ Отменить", callback_data=OwnerCB(action="import").pack())
    builder.button(text="✅ Подтвердить", callback_data=OwnerCB(action="apply").pack())
    builder.adjust(2)
    return builder.as_markup()


def _import_stamp(value: datetime) -> str:
    """Наивное время из базы — UTC. На кнопке — settings.tz, «ДД.MM ЧЧ:ММ»."""
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(settings.tz).strftime("%d.%m %H:%M")


def _history_button(row: ImportHistory) -> tuple[str, str]:
    """Подпись и колбэк одной строки истории. Отменённый импорт повторно не откатывается."""
    when = _import_stamp(row.created_at)
    if row.reverted_at is not None:
        return (
            _clip(f"✅ Отменён · {when} · {row.sheet_name}"),
            OwnerCB(action="noop", item_id=row.id).pack(),
        )
    return (
        _clip(f"↩️ {when} · {row.sheet_name} ({row.summary})"),
        OwnerCB(action="imp_pick", item_id=row.id).pack(),
    )


def import_history_keyboard(rows: Sequence[ImportHistory]) -> InlineKeyboardMarkup:
    """До пяти последних импортов. «Назад» возвращает в меню «Импорт»."""
    builder = InlineKeyboardBuilder()
    for row in rows:
        label, data = _history_button(row)
        builder.button(text=label, callback_data=data)
    builder.button(text="⬅️ Назад", callback_data=OwnerCB(action="import").pack())
    builder.adjust(1)
    return builder.as_markup()


def import_revert_keyboard(history_id: int) -> InlineKeyboardMarkup:
    """«Да, отменить импорт» откатывает запись, «Назад» возвращает к списку."""
    builder = InlineKeyboardBuilder()
    builder.button(
        text="✅ Да, отменить импорт",
        callback_data=OwnerCB(action="imp_yes", item_id=history_id).pack(),
    )
    builder.button(
        text="❌ Назад",
        callback_data=OwnerCB(action="imp_list").pack(),
    )
    builder.adjust(1)
    return builder.as_markup()


def _category_label(row: CategoryView) -> str:
    if row.is_hidden:
        return f"⚪️ {row.name} · скрыта"
    if row.free_count > 0:
        return f"🟢 {row.name} · {row.free_count} шт"
    return f"⚫️ {row.name} · пусто"


def categories_keyboard(rows: Sequence[CategoryView]) -> InlineKeyboardMarkup:
    """Одна кнопка на категорию, действие cat. Скрытая — ⚪️, с остатком — 🟢, пустая — ⚫️."""
    builder = InlineKeyboardBuilder()
    ordered = sorted(rows, key=lambda row: _SECTION_ORDER.get(row.section, len(_SECTION_ORDER)))
    for row in ordered:
        builder.button(
            text=_clip(_category_label(row)),
            callback_data=OwnerCB(action="cat", item_id=row.id).pack(),
        )
    _back(builder)
    builder.adjust(1)
    return builder.as_markup()


def category_card_keyboard(card: CategoryCard) -> InlineKeyboardMarkup:
    """Видимость, фото моделей, обнуление при свободном остатке и удаление."""
    builder = InlineKeyboardBuilder()
    if card.is_hidden:
        builder.button(
            text="Показать покупателям",
            callback_data=OwnerCB(action="cat_show", item_id=card.id).pack(),
        )
    else:
        builder.button(
            text="Скрыть от покупателей",
            callback_data=OwnerCB(action="cat_hide", item_id=card.id).pack(),
        )
    builder.button(
        text="Фото моделей",
        callback_data=OwnerCB(action="photos", item_id=card.id).pack(),
    )
    if card.free_count > 0:
        builder.button(
            text="Обнулить остатки",
            callback_data=OwnerCB(action="cat_zero", item_id=card.id).pack(),
        )
    if card.can_delete:
        builder.button(
            text="Удалить",
            callback_data=OwnerCB(action="cat_del", item_id=card.id).pack(),
        )
    builder.button(text="« Категории", callback_data=OwnerCB(action="categories").pack())
    builder.adjust(1)
    return builder.as_markup()


def category_reset_keyboard(category_id: int) -> InlineKeyboardMarkup:
    """«Да, обнулить» обнуляет свободный остаток, «Отмена» возвращает на карточку."""
    builder = InlineKeyboardBuilder()
    builder.button(
        text="Да, обнулить",
        callback_data=OwnerCB(action="cat_zero_ok", item_id=category_id).pack(),
    )
    builder.button(
        text="Отмена",
        callback_data=OwnerCB(action="cat", item_id=category_id).pack(),
    )
    builder.adjust(1)
    return builder.as_markup()


def category_delete_keyboard(category_id: int) -> InlineKeyboardMarkup:
    """«Да, удалить навсегда» удаляет, «Отмена» возвращает на карточку."""
    builder = InlineKeyboardBuilder()
    builder.button(
        text="Да, удалить навсегда",
        callback_data=OwnerCB(action="cat_ok", item_id=category_id).pack(),
    )
    builder.button(
        text="Отмена",
        callback_data=OwnerCB(action="cat", item_id=category_id).pack(),
    )
    builder.adjust(1)
    return builder.as_markup()


def photo_categories_keyboard(rows: Sequence[tuple[int, str]]) -> InlineKeyboardMarkup:
    """Строка — (category_id, подпись). Выбор категории перед списком моделей."""
    builder = InlineKeyboardBuilder()
    for category_id, label in rows:
        builder.button(
            text=_clip(label),
            callback_data=OwnerCB(action="photos", item_id=category_id).pack(),
        )
    _back(builder)
    builder.adjust(1)
    return builder.as_markup()


def _photo_mark(has_photo: bool, done: int, total: int) -> str:
    """✓ — все фото на месте. «2/3» — цвета сняты частично. Общее фото без цветов — тоже ✓."""
    if total > 0 and 0 < done < total:
        return f"{done}/{total} "
    if (total > 0 and done >= total) or has_photo:
        return "✓ "
    return ""


def _model_button(row: ModelView | tuple[int, str, bool]) -> tuple[int, str]:
    if isinstance(row, tuple):
        model_id, label, has_photo = row
        return int(model_id), f"{_photo_mark(bool(has_photo), 0, 0)}{label}"
    label = f"{row.brand_name} {row.name}"
    mark = _photo_mark(row.has_photo, row.colors_with_photo, row.colors_total)
    return row.id, f"{mark}{label}"


def photo_models_keyboard(
    rows: Sequence[ModelView | tuple[int, str, bool]],
) -> InlineKeyboardMarkup:
    """✓ — всё с фото, «2/3» — часть цветов. Кортеж (id, подпись, есть фото) — как общее фото."""
    builder = InlineKeyboardBuilder()
    for row in rows:
        model_id, label = _model_button(row)
        builder.button(
            text=_clip(label),
            callback_data=OwnerCB(action="photo", item_id=model_id).pack(),
        )
    _back(builder)
    builder.adjust(1)
    return builder.as_markup()


def photo_colors_keyboard(
    model_id: int,
    colors: Sequence[ColorView],
    category_id: int,
) -> InlineKeyboardMarkup:
    """Общее фото и цвета. ✓ — у цвета есть снимок. value_id цвета лежит в extra, 0 — общее."""
    builder = InlineKeyboardBuilder()
    builder.button(
        text="Общее фото модели",
        callback_data=OwnerCB(action="photo", item_id=model_id, extra="0").pack(),
    )
    for color in colors:
        title = f"✓ {color.value}" if color.has_photo else color.value
        builder.button(
            text=_clip(title),
            callback_data=OwnerCB(
                action="photo",
                item_id=model_id,
                extra=str(color.value_id),
            ).pack(),
        )
    builder.button(
        text="« Модели",
        callback_data=OwnerCB(action="photos", item_id=category_id).pack(),
    )
    builder.adjust(1)
    return builder.as_markup()


def photo_actions_keyboard(
    model_id: int,
    category_id: int,
    value_id: int = 0,
) -> InlineKeyboardMarkup:
    """«Добавить фото» ждёт снимки, «Очистить все фото» снимает все. value_id цвета — в extra."""
    extra = str(value_id)
    builder = InlineKeyboardBuilder()
    builder.button(
        text="Добавить фото",
        callback_data=OwnerCB(action="photo_new", item_id=model_id, extra=extra).pack(),
    )
    builder.button(
        text="Очистить все фото",
        callback_data=OwnerCB(action="photo_clear", item_id=model_id, extra=extra).pack(),
    )
    builder.button(
        text="« Модели",
        callback_data=OwnerCB(action="photos", item_id=category_id).pack(),
    )
    _back(builder)
    builder.adjust(1)
    return builder.as_markup()


def photo_collect_keyboard(model_id: int, value_id: int = 0) -> InlineKeyboardMarkup:
    """«Готово» заканчивает приём, «Очистить все фото» снимает все. value_id цвета — в extra."""
    extra = str(value_id)
    builder = InlineKeyboardBuilder()
    builder.button(
        text="Готово",
        callback_data=OwnerCB(action="photo_done", item_id=model_id, extra=extra).pack(),
    )
    builder.button(
        text="Очистить все фото",
        callback_data=OwnerCB(action="photo_clear", item_id=model_id, extra=extra).pack(),
    )
    builder.adjust(1)
    return builder.as_markup()
