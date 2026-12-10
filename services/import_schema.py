"""Схемы трёх листов каталога: строка таблицы → позиции или ошибка.

Ключи `cells` — названия столбцов из `required` и `optional`
(«фирма», «цвет», «цена продажи»), уже без лишних пробелов по краям.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import ClassVar

from utils.sheet import normalize_flex, parse_color_cell, parse_price, parse_sheet_qty

STICKS_CATEGORY = "Клюшки"
ACCESSORIES_CATEGORY = "Аксессуары"
STANDARD_COLOR = "Стандарт"

_QTY = "количество"
_PRICE = "цена продажи"


@dataclass(frozen=True)
class ImportRow:
    """Одна позиция каталога. Клюшка с несколькими цветами даёт несколько позиций."""

    category: str
    brand: str
    model: str
    attributes: dict[str, str]
    quantity: int
    price: int


@dataclass(frozen=True)
class RowError:
    """Строку нельзя импортировать. row_num — номер в таблице, шапка считается первой."""

    row_num: int
    message: str


class SheetSchema(ABC):
    """Формат листа: раздел, gid, столбцы и разбор одной строки."""

    section: ClassVar[str]
    required: ClassVar[tuple[str, ...]]
    optional: ClassVar[tuple[str, ...]] = ()

    def __init__(self, gid: str) -> None:
        self.gid = gid

    @abstractmethod
    def parse_row(self, row_num: int, cells: dict[str, str]) -> list[ImportRow] | RowError:
        """Ячейки одной строки → позиции каталога или ошибка с номером строки."""

    def _texts(
        self,
        row_num: int,
        cells: dict[str, str],
        columns: tuple[str, ...],
    ) -> tuple[str, ...] | RowError:
        values: list[str] = []
        for column in columns:
            value = cells.get(column, "").strip()
            if not value:
                return RowError(row_num, f"пустой столбец «{column}»")
            values.append(value)
        return tuple(values)

    def _quantity(self, row_num: int, cells: dict[str, str]) -> int | RowError:
        raw = cells.get(_QTY, "").strip()
        if not raw:
            return RowError(row_num, f"пустой столбец «{_QTY}»")
        quantity = parse_sheet_qty(raw)
        if quantity is None:
            return RowError(row_num, f"непонятное количество «{raw}»")
        return quantity

    def _price(self, row_num: int, cells: dict[str, str]) -> int | RowError:
        raw = cells.get(_PRICE, "").strip()
        if not raw:
            return RowError(row_num, f"пустой столбец «{_PRICE}»")
        price = parse_price(raw)
        if price is None:
            return RowError(row_num, f"непонятная цена «{raw}»")
        return int(price)

    def _common(
        self,
        row_num: int,
        cells: dict[str, str],
        columns: tuple[str, ...],
    ) -> tuple[tuple[str, ...], int, int] | RowError:
        fields = self._texts(row_num, cells, columns)
        if isinstance(fields, RowError):
            return fields
        quantity = self._quantity(row_num, cells)
        if isinstance(quantity, RowError):
            return quantity
        price = self._price(row_num, cells)
        if isinstance(price, RowError):
            return price
        return fields, quantity, price


class SticksSchema(SheetSchema):
    """Клюшки. Цвет «4 белый, 5 бордовый» — две позиции, пустая ячейка — «Стандарт»."""

    section = "sticks"
    required = ("фирма", "модель", "хват", "флекс", "загиб", _QTY, _PRICE)
    optional = ("цвет",)

    def parse_row(self, row_num: int, cells: dict[str, str]) -> list[ImportRow] | RowError:
        packed = self._common(row_num, cells, ("фирма", "модель", "хват", "флекс", "загиб"))
        if isinstance(packed, RowError):
            return packed
        (brand, model, grip, flex, curve), quantity, price = packed

        colors, error = parse_color_cell(cells.get("цвет", ""), quantity)
        if error is not None or not colors:
            return RowError(row_num, error or "непонятный цвет")

        rows: list[ImportRow] = []
        for part_qty, color in colors:
            # Пустая ячейка и нераспределённый остаток в каталоге называются «Стандарт».
            color_name = STANDARD_COLOR if color is None else color
            rows.append(
                ImportRow(
                    category=STICKS_CATEGORY,
                    brand=brand,
                    model=model,
                    attributes={
                        "Хват": grip,
                        "Цвет": color_name,
                        "Флекс": normalize_flex(flex),
                        "Загиб": curve,
                    },
                    quantity=part_qty,
                    price=price,
                )
            )
        return rows


class GearSchema(SheetSchema):
    """Форма. Категория берётся из строки, цвет — если ячейка заполнена."""

    section = "gear"
    required = ("категория", "фирма", "модель", "размер", _QTY, _PRICE)
    optional = ("цвет",)

    def parse_row(self, row_num: int, cells: dict[str, str]) -> list[ImportRow] | RowError:
        packed = self._common(row_num, cells, ("категория", "фирма", "модель", "размер"))
        if isinstance(packed, RowError):
            return packed
        (category, brand, model, size), quantity, price = packed
        attributes = {"Размер": size}
        color = cells.get("цвет", "").strip()
        if color:
            attributes["Цвет"] = color
        return [
            ImportRow(
                category=category,
                brand=brand,
                model=model,
                attributes=attributes,
                quantity=quantity,
                price=price,
            )
        ]


class AccessoriesSchema(SheetSchema):
    """Аксессуары. Наименование листа — это модель, категория одна на весь лист."""

    section = "accessories"
    required = ("фирма", "наименование", _QTY, _PRICE)
    optional = ()

    def parse_row(self, row_num: int, cells: dict[str, str]) -> list[ImportRow] | RowError:
        packed = self._common(row_num, cells, ("фирма", "наименование"))
        if isinstance(packed, RowError):
            return packed
        (brand, name), quantity, price = packed
        return [
            ImportRow(
                category=ACCESSORIES_CATEGORY,
                brand=brand,
                model=name,
                attributes={},
                quantity=quantity,
                price=price,
            )
        ]
