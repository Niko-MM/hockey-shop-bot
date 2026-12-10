"""Шаги витрины: вопрос, кнопки и запись выбора.

Один шаг — один вопрос покупателю. Кнопки считают свободные штуки.
Флекс идёт числом, остальные имена — по алфавиту.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass

from services.catalog.selection import Selection
from services.catalog.stock import StockItem

# Заголовки разделов. Тот же текст, что на кнопках меню.
SECTION_TITLES = {
    "sticks": "Клюшки",
    "gear": "Форма",
    "accessories": "Аксессуары",
}

# «Какой хват?», а не «Хват?»: так покупатель уже видит эти вопросы.
_ASK = {
    "Хват": "Какой хват?",
    "Цвет": "Какой цвет?",
    "Флекс": "Какой флекс?",
    "Загиб": "Какой загиб?",
}


@dataclass(frozen=True)
class Option:
    """Кнопка шага. id уходит в Selection, title видит покупатель."""

    id: int
    title: str


def empty_text(section: str) -> str:
    """Пустой остаток. Тот же текст, что раньше был у пустой фирмы и модели."""
    title = SECTION_TITLES.get(section, "Каталог")
    return f"{title}.\n\nПока нет."


def _section_title(selection: Selection) -> str:
    return SECTION_TITLES.get(selection.section, "Каталог")


def _label(name: str, qty: int) -> str:
    return f"{name} · {qty}"


def _option_name(option: Option) -> str:
    name, _sep, _qty = option.title.partition(" · ")
    return name


def _group(items: list[StockItem], identify) -> list[tuple[int, str, int]]:
    """Складывает free одинаковых кнопок. identify → (id, имя) или None, если позиции это поле не нужно."""
    buckets: dict[int, tuple[str, int]] = {}
    for item in items:
        found = identify(item)
        if found is None:
            continue
        item_id, name = found
        current = buckets.get(item_id)
        buckets[item_id] = (name, item.free if current is None else current[1] + item.free)
    return [(item_id, name, qty) for item_id, (name, qty) in buckets.items() if qty > 0]


def _attr_text(item: StockItem, attr_name: str) -> str | None:
    for _value_id, name, value in item.values.values():
        if name == attr_name:
            return value
    return None


class Step(ABC):
    """Один вопрос пайплайна.

    key совпадает с ключом Selection: category, brand, model, qty, attr:<id>.
    """

    @property
    @abstractmethod
    def key(self) -> str:
        """Ключ выбора."""

    @abstractmethod
    def question(self, selection: Selection, items: list[StockItem]) -> str:
        """Текст сообщения. Пустой items — «Пока нет»."""

    @abstractmethod
    def options(self, items: list[StockItem]) -> list[Option]:
        """Кнопки по уже отфильтрованному остатку."""

    def apply(self, selection: Selection, option_id: int, auto: bool = False) -> None:
        """Пишет ответ. auto=True — вариант был один, покупателя не спрашивали."""
        selection.pick(self.key, option_id, auto=auto)

    @abstractmethod
    def is_done(self, selection: Selection) -> bool:
        """Ответ уже записан."""

    def sort_key(self, option: Option) -> tuple:
        """Порядок кнопок. Имя без числа штук, затем id."""
        return (_option_name(option).casefold(), option.id)

    def _options(self, rows: list[tuple[int, str, int]]) -> list[Option]:
        built = [Option(item_id, _label(name, qty)) for item_id, name, qty in rows]
        built.sort(key=self.sort_key)
        return built


class CategoryStep(Step):
    """Раздел «Форма»: сначала категория, потом фирма."""

    @property
    def key(self) -> str:
        return "category"

    def question(self, selection: Selection, items: list[StockItem]) -> str:
        if not items:
            return empty_text(selection.section)
        return f"{_section_title(selection)}. Что смотрим?"

    def options(self, items: list[StockItem]) -> list[Option]:
        rows = _group(items, lambda item: (item.category_id, item.category_name))
        return self._options(rows)

    def is_done(self, selection: Selection) -> bool:
        return selection.category_id is not None


class BrandStep(Step):
    """Фирма внутри уже выбранной категории или всего раздела."""

    @property
    def key(self) -> str:
        return "brand"

    def question(self, selection: Selection, items: list[StockItem]) -> str:
        if not items:
            return empty_text(selection.section)
        if selection.section == "gear" and selection.category_id is not None:
            return f"{items[0].category_name}. Какая фирма?"
        return f"{_section_title(selection)}. Какая фирма?"

    def options(self, items: list[StockItem]) -> list[Option]:
        rows = _group(items, lambda item: (item.brand_id, item.brand_name))
        return self._options(rows)

    def is_done(self, selection: Selection) -> bool:
        return selection.brand_id is not None


class ModelStep(Step):
    """Модель выбранной фирмы."""

    @property
    def key(self) -> str:
        return "model"

    def question(self, selection: Selection, items: list[StockItem]) -> str:
        if not items:
            return empty_text(selection.section)
        brand = items[0].brand_name
        if selection.section == "gear":
            return f"{items[0].category_name} · {brand}. Какая модель?"
        return f"{_section_title(selection)} · {brand}. Какая модель?"

    def options(self, items: list[StockItem]) -> list[Option]:
        rows = _group(items, lambda item: (item.model_id, item.model_name))
        return self._options(rows)

    def is_done(self, selection: Selection) -> bool:
        return selection.model_id is not None


class AttributeStep(Step):
    """Поле категории: хват, цвет, флекс, размер.

    attr_id — id CategoryAttribute, чтобы ключ совпал с Selection (attr:<id>).
    У «Флекс» порядок числовой: 65, 70, 75, 85, а не как строки.
    """

    def __init__(self, attr_id: int, attr_name: str) -> None:
        self.attr_id = attr_id
        self.attr_name = attr_name

    @property
    def key(self) -> str:
        return f"attr:{self.attr_id}"

    def question(self, selection: Selection, items: list[StockItem]) -> str:
        if not items:
            return empty_text(selection.section)
        model = items[0].model_name
        if self.attr_name == "Загиб":
            flex = _attr_text(items[0], "Флекс")
            if flex:
                return f"{model} · флекс {flex}. Какой загиб?"
        ask = _ASK.get(self.attr_name, f"{self.attr_name}?")
        return f"{model}. {ask}"

    def options(self, items: list[StockItem]) -> list[Option]:
        rows = _group(items, self._value)
        return self._options(rows)

    def is_done(self, selection: Selection) -> bool:
        return any(attr_id == self.attr_id for attr_id, _value_id in selection.picked)

    def sort_key(self, option: Option) -> tuple:
        name = _option_name(option)
        if self.attr_name == "Флекс":
            number = _flex_number(name)
            if number is not None:
                return (0, number, option.id)
            return (1, name.casefold(), option.id)
        return (name.casefold(), option.id)

    def _value(self, item: StockItem) -> tuple[int, str] | None:
        slot = item.values.get(self.attr_id)
        if slot is None:
            return None
        value_id, _attr_name, value = slot
        return value_id, value


class QtyStep(Step):
    """Сколько штук. Кнопок не больше max_qty и не больше свободного остатка.

    max_qty is None — потолка нет, только остаток. Так у аксессуаров.
    """

    def __init__(self, max_qty: int | None) -> None:
        self.max_qty = max_qty

    @property
    def key(self) -> str:
        return "qty"

    def question(self, selection: Selection, items: list[StockItem]) -> str:
        if not items:
            return empty_text(selection.section)
        model = items[0].model_name
        if selection.section == "sticks":
            return f"{model}. Сколько клюшек?"
        return f"{model}. Сколько?"

    def options(self, items: list[StockItem]) -> list[Option]:
        free = sum(item.free for item in items)
        if free <= 0:
            return []
        limit = free if self.max_qty is None else min(self.max_qty, free)
        if limit <= 0:
            return []
        built = [Option(number, str(number)) for number in range(1, limit + 1)]
        built.sort(key=self.sort_key)
        return built

    def is_done(self, selection: Selection) -> bool:
        return selection.qty > 0

    def sort_key(self, option: Option) -> tuple:
        return (option.id,)


def _flex_number(name: str) -> int | float | None:
    """Целый флекс и десятичный. «70/75» и прочий текст — не число."""
    if name.isdigit():
        return int(name)
    try:
        return float(name)
    except ValueError:
        return None
