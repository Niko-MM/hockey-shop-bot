"""Схемы трёх листов каталога: строка таблицы → позиции или ошибка.

Ключи `cells` — названия столбцов из `required` и `optional`
(«фирма», «цвет», «цена продажи»), уже без лишних пробелов по краям.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import ClassVar

from db.shop_seed import CATEGORIES, SYSTEM_CATEGORIES
from utils.sheet import normalize_flex, normalize_name, parse_color_cell, parse_price, parse_sheet_qty

STICKS_CATEGORY = "Клюшки"
ACCESSORIES_CATEGORY = "Аксессуары"
STANDARD = "Стандарт"

_QTY = "количество"
_PRICE = "цена продажи"

# Имена листа, которые в каталоге называются иначе. Ключ — normalize_name.
CATEGORY_ALIASES: dict[str, str] = {
    normalize_name("трусы"): "Шорты",
    normalize_name("термобелье"): "Термо",
    normalize_name("термобельё"): "Термо",
    normalize_name("краги"): "Перчатки",
    normalize_name("перчатки/краги"): "Перчатки",
}

# Системная категория и её раздел. Чужое имя в строке листа — ошибка.
_SYSTEM_SECTION: dict[str, tuple[str, str]] = {
    normalize_name(name): (name, section)
    for name, section, _fields in CATEGORIES
    if name in SYSTEM_CATEGORIES
}


def canonical_category(raw: str) -> str:
    """Алиас листа или исходное имя без лишних пробелов."""
    cleaned = " ".join(raw.split())
    return CATEGORY_ALIASES.get(normalize_name(cleaned), cleaned)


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

    def owns(self, category_name: str) -> bool:
        """Категории своего раздела. Системное имя чужого раздела — нет."""
        found = _SYSTEM_SECTION.get(normalize_name(category_name))
        if found is None:
            return True
        return found[1] == self.section

    def _foreign_category(self, row_num: int, category: str) -> RowError | None:
        found = _SYSTEM_SECTION.get(normalize_name(category))
        if found is None or found[1] == self.section:
            return None
        official, _owner = found
        return RowError(row_num, f"категория «{official}» относится к другому разделу")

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

    def owns(self, category_name: str) -> bool:
        """Только «Клюшки»: «Вратарские клюшки» этот лист не ведёт."""
        return normalize_name(category_name) == normalize_name(STICKS_CATEGORY)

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
            color_name = STANDARD if color is None else color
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
    """Форма. Категория берётся из строки, пустые модель и цвет — «Стандарт»."""

    section = "gear"
    required = ("категория", "фирма", "размер", _QTY, _PRICE)
    optional = ("модель", "цвет")

    def owns(self, category_name: str) -> bool:
        """Любая категория раздела «Форма»."""
        return super().owns(category_name)

    def parse_row(self, row_num: int, cells: dict[str, str]) -> list[ImportRow] | RowError:
        packed = self._common(row_num, cells, ("категория", "фирма", "размер"))
        if isinstance(packed, RowError):
            return packed
        (category_raw, brand, size), quantity, price = packed
        category = canonical_category(category_raw)
        foreign = self._foreign_category(row_num, category)
        if foreign is not None:
            return foreign
        model = cells.get("модель", "").strip() or STANDARD
        color = cells.get("цвет", "").strip() or STANDARD
        return [
            ImportRow(
                category=category,
                brand=brand,
                model=model,
                attributes={"Размер": size, "Цвет": color},
                quantity=quantity,
                price=price,
            )
        ]


class AccessoriesSchema(SheetSchema):
    """Аксессуары. Категория берётся из строки, наименование — модель, пустой цвет — «Стандарт»."""

    section = "accessories"
    required = ("категория", "фирма", "наименование", _QTY, _PRICE)
    optional = ("цвет",)

    def owns(self, category_name: str) -> bool:
        """Любая категория раздела «Аксессуары»."""
        return super().owns(category_name)

    def parse_row(self, row_num: int, cells: dict[str, str]) -> list[ImportRow] | RowError:
        packed = self._common(row_num, cells, ("категория", "фирма", "наименование"))
        if isinstance(packed, RowError):
            return packed
        (category_raw, brand, name), quantity, price = packed
        category = canonical_category(category_raw)
        foreign = self._foreign_category(row_num, category)
        if foreign is not None:
            return foreign
        color = cells.get("цвет", "").strip() or STANDARD
        return [
            ImportRow(
                category=category,
                brand=brand,
                model=name,
                attributes={"Цвет": color},
                quantity=quantity,
                price=price,
            )
        ]
