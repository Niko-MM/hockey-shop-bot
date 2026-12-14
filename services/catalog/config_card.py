"""Карточка комбинации: текст, сводка для персонала, фото и кнопки значений.

Покупатель видит все неслужебные поля выбранной партии, даже если выбирать
не из чего. Кнопки есть только там, где значений несколько. «Стандарт»
в тексте не показывается, а на кнопке выбора называется «Базовый».
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from services.catalog.configurator import Config, limit, matched, value_options, visible_fields
from services.catalog.display import display_name, join_visible
from services.catalog.sections import FieldSpec
from services.catalog.stock import StockItem
from utils.money import format_money


@dataclass(frozen=True)
class ValueButton:
    """Кнопка одного значения. active — оно выбрано в комбинации."""

    value_id: int
    title: str
    active: bool


@dataclass(frozen=True)
class FieldRow:
    """Кнопки поля, у которого в партиях больше одного значения."""

    field: FieldSpec
    buttons: tuple[ValueButton, ...]


@dataclass(frozen=True)
class ConfigCard:
    """Собранная карточка.

    text — покупателю: заголовок, поля, пустая строка, цена.
    summary — персоналу и в «Заявка принята»: те же поля, цена и количество.
    photo — первый снимок первой подходящей партии, у которой он есть.
    """

    text: str
    summary: str
    photo: str | None
    rows: tuple[FieldRow, ...]
    qty: int
    limit: int
    total: int

    @classmethod
    def build(
        cls,
        items: list[StockItem],
        fields: Sequence[FieldSpec],
        config: Config,
        max_qty: int | None,
    ) -> ConfigCard:
        """Собирает карточку. items — свободные партии модели; хотя бы одна подходит под config.

        Строки полей идут по fields. Нет значения у первой подходящей партии,
        пустое и «Стандарт» пропускаются. Кнопки — по visible_fields всех партий.
        """
        chosen = matched(items, config)
        head = chosen[0]
        title = join_visible([head.brand_name, head.model_name]) or head.category_name
        attrs = _attr_lines(head, fields)
        price, total = price_line(chosen, config.qty)
        text = "\n".join([title, *attrs, "", price])
        summary = "\n".join([title, *attrs, price, f"Количество: {config.qty}"])
        rows = tuple(
            FieldRow(field, _buttons(items, field, config))
            for field in visible_fields(items, fields)
        )
        return cls(
            text=text,
            summary=summary,
            photo=_first_photo(chosen),
            rows=rows,
            qty=config.qty,
            limit=limit(items, config, max_qty),
            total=total,
        )


def price_line(chosen: list[StockItem], qty: int) -> tuple[str, int]:
    """Цена qty штук и сумма. Партии идут по списку, из каждой берётся min(осталось, free).

    Соседние куски одной цены склеиваются. Одна штука одной цены — без множителя.
    Несколько штук или несколько цен — части через « + » и итог после « = ».
    """
    parts: list[tuple[int, int]] = []
    left = qty
    for item in chosen:
        take = min(left, item.free)
        if take <= 0:
            continue
        if parts and parts[-1][0] == item.price:
            price, count = parts[-1]
            parts[-1] = (price, count + take)
        else:
            parts.append((item.price, take))
        left -= take
        if left <= 0:
            break
    total = sum(price * count for price, count in parts)
    return _price_text(parts, total), total


def _attr_lines(head: StockItem, fields: Sequence[FieldSpec]) -> list[str]:
    """«Имя поля: значение» по порядку раздела. Служебное и пустое значение пропускается."""
    lines: list[str] = []
    for field in fields:
        slot = head.values.get(field.attr_id)
        if slot is None:
            continue
        shown = display_name(slot[2])
        if not shown:
            continue
        lines.append(f"{field.name}: {shown}")
    return lines


def _buttons(
    items: list[StockItem], field: FieldSpec, config: Config
) -> tuple[ValueButton, ...]:
    """Значения поля по сортировке витрины. Активно то, что записано в комбинации."""
    picked = config.picked.get(field.attr_id)
    return tuple(
        ValueButton(
            value_id=value_id,
            title=display_name(raw, fallback="Базовый"),
            active=(value_id == picked),
        )
        for value_id, raw in value_options(items, field)
    )


def _first_photo(chosen: list[StockItem]) -> str | None:
    """Первый file_id первой партии с непустым photo_file_ids."""
    for item in chosen:
        if item.photo_file_ids:
            return item.photo_file_ids[0]
    return None


def _price_text(parts: list[tuple[int, int]], total: int) -> str:
    """Одна штука одной цены — без множителя. Иначе каждая часть «цена × N шт» и сумма."""
    if not parts:
        return f"Цена: {format_money(0)}"
    if len(parts) == 1 and parts[0][1] == 1:
        return f"Цена: {format_money(parts[0][0])}"
    chunks = [f"{format_money(price)} × {count} шт" for price, count in parts]
    return f"Цена: {' + '.join(chunks)} = {format_money(total)}"
