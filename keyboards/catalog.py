"""Кнопки витрины: вопрос, карточка товара, конфигуратор и ссылка продавцу."""

import logging
from urllib.parse import quote

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder

from config import settings
from keyboards.callbacks import CatalogCB, CfgCB
from services.catalog.config_card import ConfigCard, FieldRow
from utils.money import format_money

logger = logging.getLogger(__name__)

# 100 — потолок inline-кнопок Telegram. 98 вариантов и отдельная «Назад» остаются внутри.
_MAX_STEP_OPTIONS = 98
# До четырёх значений поле умещается в один ряд, дальше ряд уже по три.
_ONE_ROW = 4
_WRAPPED_ROW = 3
# 30 на поле: несколько полей, количество и «Назад» должны уместиться в 100 кнопок Telegram.
_MAX_FIELD_BUTTONS = 30


def step_keyboard(options, step_key: str, back: bool = True) -> InlineKeyboardMarkup:
    """Кнопки одного вопроса. options — Option или пары (id, подпись).

    Нажатие несёт step_key и id варианта. «Назад» — шаг back.
    В кнопки попадают первые 98 вариантов: дальше клавиатура Telegram не примет.
    """
    shown = list(options)
    if len(shown) > _MAX_STEP_OPTIONS:
        logger.warning(
            "Шаг %s: %s вариантов, в кнопки войдут первые %s",
            step_key,
            len(shown),
            _MAX_STEP_OPTIONS,
        )
        shown = shown[:_MAX_STEP_OPTIONS]
    builder = InlineKeyboardBuilder()
    for option in shown:
        option_id, title = _option(option)
        builder.button(
            text=title,
            callback_data=CatalogCB(step=step_key, value=option_id).pack(),
        )
    if back:
        builder.button(text="« Назад", callback_data=CatalogCB(step="back").pack())
    builder.adjust(1)
    return builder.as_markup()


def order_keyboard() -> InlineKeyboardMarkup:
    """«Оформить заявку» — шаг checkout, «Назад» — шаг back."""
    builder = InlineKeyboardBuilder()
    builder.button(
        text="Оформить заявку",
        callback_data=CatalogCB(step="checkout").pack(),
    )
    builder.button(text="« Назад", callback_data=CatalogCB(step="back").pack())
    builder.adjust(1)
    return builder.as_markup()


def confirm_keyboard() -> InlineKeyboardMarkup:
    """«Подтвердить» — шаг confirm, «Назад» — шаг back."""
    builder = InlineKeyboardBuilder()
    builder.button(
        text="Подтвердить",
        callback_data=CatalogCB(step="confirm").pack(),
    )
    builder.button(text="« Назад", callback_data=CatalogCB(step="back").pack())
    builder.adjust(1)
    return builder.as_markup()


def seller_keyboard(text: str) -> InlineKeyboardMarkup | None:
    """Кнопка в чат продавца с уже подставленным текстом брони.

    Ник не задан — кнопки нет.
    """
    nick = settings.seller_chat.strip().lstrip("@")
    if not nick:
        return None
    url = f"https://t.me/{nick}?text={quote(text)}"
    return InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="Написать продавцу", url=url)]]
    )


def configurator_keyboard(
    card: ConfigCard, version: int, *, back: bool
) -> InlineKeyboardMarkup:
    """Кнопки карточки. version попадает в каждый колбэк как v.

    До четырёх значений поля — один ряд, дальше ряды по три.
    Больше 30 значений на поле отрезается: у Telegram потолок 100 кнопок.
    Количество показывается, только если можно взять больше одной штуки.
    """
    rows: list[list[InlineKeyboardButton]] = []
    for field_row in card.rows:
        rows.extend(_value_rows(field_row, version))
    if card.limit > 1:
        rows.append(_qty_row(card.qty, version))
    rows.append([
        _cfg_button(f"✅ Забронировать · {format_money(card.total)}", "buy", version)
    ])
    if back:
        rows.append([_cfg_button("« Назад", "back", version)])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _value_rows(field_row: FieldRow, version: int) -> list[list[InlineKeyboardButton]]:
    """Ряды значений одного поля. Лишние сверх 30 отрезаются."""
    buttons = field_row.buttons
    if len(buttons) > _MAX_FIELD_BUTTONS:
        logger.warning(
            "Поле %s: %s вариантов, в кнопки войдут первые %s",
            field_row.field.attr_id,
            len(buttons),
            _MAX_FIELD_BUTTONS,
        )
        buttons = buttons[:_MAX_FIELD_BUTTONS]
    packed = [
        _cfg_button(
            f"✅ {button.title}" if button.active else button.title,
            "attr",
            version,
            attr=field_row.field.attr_id,
            value=button.value_id,
        )
        for button in buttons
    ]
    width = _ONE_ROW if len(packed) <= _ONE_ROW else _WRAPPED_ROW
    return [packed[index : index + width] for index in range(0, len(packed), width)]


def _qty_row(qty: int, version: int) -> list[InlineKeyboardButton]:
    """Минус, текущее количество и плюс."""
    return [
        _cfg_button("−", "dec", version),
        _cfg_button(f"{qty} шт", "noop", version),
        _cfg_button("+", "inc", version),
    ]


def _cfg_button(
    text: str,
    action: str,
    version: int,
    *,
    attr: int = 0,
    value: int = 0,
) -> InlineKeyboardButton:
    return InlineKeyboardButton(
        text=text,
        callback_data=CfgCB(action=action, attr=attr, value=value, v=version).pack(),
    )


def _option(option) -> tuple[int, str]:
    if isinstance(option, tuple):
        return int(option[0]), str(option[1])
    return int(option.id), str(option.title)
