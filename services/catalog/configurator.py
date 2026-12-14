"""Комбинация карточки: видимые поля, первая сборка с остатком и лимит штук.

Чистая логика, без Telegram и базы. Сортировка «Флекс» повторяет AttributeStep,
но шаг сюда не импортируется: вопросы полей заменит карточка.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from services.catalog.sections import FieldSpec
from services.catalog.stock import StockItem


@dataclass
class Config:
    """Выбранная комбинация модели.

    picked — id поля → id значения, все поля комбинации в порядке раздела.
    """

    model_id: int
    picked: dict[int, int]
    qty: int = 1

    def to_state(self) -> dict[str, int | list[list[int]]]:
        """Снимок для FSM. Только списки и целые числа, порядок полей сохраняется."""
        return {
            "model_id": self.model_id,
            "picked": [[attr_id, value_id] for attr_id, value_id in self.picked.items()],
            "qty": self.qty,
        }

    @classmethod
    def from_state(cls, data: object) -> Config:
        """Собирает комбинацию из снимка. Мусор даёт ValueError или TypeError."""
        if not isinstance(data, dict):
            raise TypeError("Снимок комбинации должен быть словарём")
        try:
            model_raw = data["model_id"]
            picked_raw = data["picked"]
            qty_raw = data["qty"]
        except KeyError as exc:
            raise ValueError("В снимке нет model_id, picked или qty") from exc
        return cls(
            model_id=_require_int(model_raw),
            picked=_require_picked(picked_raw),
            qty=_require_int(qty_raw),
        )


def model_items(items: list[StockItem], model_id: int) -> list[StockItem]:
    """Партии модели, которые ещё можно взять. Порядок списка сохраняется."""
    return [item for item in items if item.model_id == model_id and item.free > 0]


def present_fields(items: list[StockItem], fields: Sequence[FieldSpec]) -> list[FieldSpec]:
    """Поля раздела, которые есть хотя бы у одной партии. Порядок раздела сохраняется."""
    return [field for field in fields if _value_ids(items, field.attr_id)]


def visible_fields(items: list[StockItem], fields: Sequence[FieldSpec]) -> list[FieldSpec]:
    """Поля, у которых в партиях больше одного value_id.

    Единственное значение, в том числе одно «Стандарт», выбора не даёт.
    """
    return [field for field in fields if len(_value_ids(items, field.attr_id)) > 1]


def value_sort_key(field_name: str, raw: str, value_id: int) -> tuple:
    """Порядок значения. У «Флекс» число, «70/75» после чисел; остальные — по тексту.

    Та же схема, что у AttributeStep.sort_key. Шаг не импортируем: его уберут.
    """
    if field_name == "Флекс":
        number = _flex_number(raw)
        if number is not None:
            return (0, number, value_id)
        return (1, raw.casefold(), value_id)
    return (raw.casefold(), value_id)


def value_options(items: list[StockItem], field: FieldSpec) -> list[tuple[int, str]]:
    """Различные значения поля: (value_id, текст) по value_sort_key."""
    options = _field_options(items, field)
    return sorted(options.items(), key=lambda pair: value_sort_key(field.name, pair[1], pair[0]))


def matched(items: list[StockItem], config: Config) -> list[StockItem]:
    """Партии, где каждое выбранное поле есть и value_id совпал. Порядок прежний."""
    picked = config.picked
    return [
        item
        for item in items
        if all(_has_value(item, attr_id, value_id) for attr_id, value_id in picked.items())
    ]


def limit(items: list[StockItem], config: Config, max_qty: int | None) -> int:
    """Сколько штук можно взять: потолок раздела и свободный остаток подходящих партий.

    Без потолка — сумма free. Ничего не подошло — 0.
    """
    free = sum(item.free for item in matched(items, config))
    if max_qty is None:
        return free
    return min(max_qty, free)


def initial(items: list[StockItem], fields: Sequence[FieldSpec]) -> Config | None:
    """Первая комбинация с остатком. Нет свободных партий — None.

    Поля идут по порядку раздела. На каждом берётся первое по сортировке значение
    среди ещё подходящих партий, и кандидаты сужаются до него. Поле, которого
    у оставшихся партий нет, пропускается. qty = 1.
    """
    candidates = [item for item in items if item.free > 0]
    if not candidates:
        return None
    model_id = candidates[0].model_id
    picked: dict[int, int] = {}
    for field in present_fields(candidates, fields):
        options = _field_options(candidates, field)
        if not options:
            continue
        value_id = min(
            options,
            key=lambda vid: value_sort_key(field.name, options[vid], vid),
        )
        picked[field.attr_id] = value_id
        candidates = [item for item in candidates if _has_value(item, field.attr_id, value_id)]
    return Config(model_id=model_id, picked=picked, qty=1)


def _value_ids(items: list[StockItem], attr_id: int) -> set[int]:
    found: set[int] = set()
    for item in items:
        slot = item.values.get(attr_id)
        if slot is not None:
            found.add(slot[0])
    return found


def _field_options(items: list[StockItem], field: FieldSpec) -> dict[int, str]:
    options: dict[int, str] = {}
    for item in items:
        slot = item.values.get(field.attr_id)
        if slot is None:
            continue
        value_id, _name, raw = slot
        options.setdefault(value_id, raw)
    return options


def _has_value(item: StockItem, attr_id: int, value_id: int) -> bool:
    slot = item.values.get(attr_id)
    return slot is not None and slot[0] == value_id


def _flex_number(raw: str) -> int | float | None:
    """Целый флекс и десятичный. «70/75» и прочий текст — не число."""
    if raw.isdigit():
        return int(raw)
    try:
        return float(raw)
    except ValueError:
        return None


def _require_int(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError("Ожидалось целое число")
    return value


def _require_picked(raw: object) -> dict[int, int]:
    if not isinstance(raw, list):
        raise TypeError("picked должен быть списком")
    picked: dict[int, int] = {}
    for pair in raw:
        if not isinstance(pair, list) or len(pair) != 2:
            raise ValueError("Пара поля должна быть списком из двух чисел")
        attr_id = _require_int(pair[0])
        value_id = _require_int(pair[1])
        if attr_id in picked:
            raise ValueError("Поле в комбинации повторяется")
        picked[attr_id] = value_id
    return picked
