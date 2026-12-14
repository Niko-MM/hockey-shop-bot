"""Шаги витрины: вопрос, кнопки и запись выбора.

Один шаг — один вопрос покупателю. На кнопке имя, без числа штук.
Категории идут по позиции витрины, флекс — числом, остальные имена — по алфавиту.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass

from services.catalog.display import display_name, is_standard, join_visible
from services.catalog.selection import Selection
from services.catalog.stock import StockItem
from utils.money import format_money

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


def _picked_title(item: StockItem, selection: Selection) -> str:
    """Модель и уже выбранные значения в порядке selection.picked.

    «Стандарт» — пустая модель или цвет в листе, покупатель его не видит.
    """
    parts = []
    if not is_standard(item.model_name):
        parts.append(display_name(item.model_name))
    for attr_id, _value_id in selection.picked:
        slot = item.values.get(attr_id)
        if slot is None or is_standard(slot[2]):
            continue
        parts.append(display_name(slot[2]))
    return " · ".join(parts)


def _category_label(selection: Selection, items: list[StockItem]) -> str:
    """Имя выбранной категории. В разделе клюшек остаётся заголовок раздела."""
    if selection.section != "sticks" and selection.category_id is not None:
        return items[0].category_name
    return _section_title(selection)


def _sentence(title: str, ask: str) -> str:
    """«JetSpeed. Какой флекс?». Пустой заголовок — только сам вопрос."""
    if not title:
        return ask
    return f"{title}. {ask}"


def _model_title(name: str, low: int, high: int) -> str:
    """«Имя · 7 000 ₽» или «Имя · от 6 500 ₽», если партии расходятся в цене."""
    money = format_money(low)
    if low == high:
        return f"{name} · {money}"
    return f"{name} · от {money}"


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
        """Порядок кнопок. Полное имя, затем id."""
        return (option.title.casefold(), option.id)

    def _options(self, rows: list[tuple[int, str, int]]) -> list[Option]:
        built = [Option(item_id, name) for item_id, name, _qty in rows]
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
        """Свободный остаток, порядок — позиция категории, потом имя."""
        rows = _group(items, lambda item: (item.category_id, item.category_name))
        position: dict[int, int] = {}
        for item in items:
            position.setdefault(item.category_id, item.category_position)
        built = [Option(item_id, name) for item_id, name, _qty in rows]
        built.sort(
            key=lambda option: (
                position[option.id],
                option.title.casefold(),
                option.id,
            )
        )
        return built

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
        return f"{_category_label(selection, items)}. Какая фирма?"

    def options(self, items: list[StockItem]) -> list[Option]:
        rows = _group(items, lambda item: (item.brand_id, item.brand_name))
        return self._options(rows)

    def is_done(self, selection: Selection) -> bool:
        return selection.brand_id is not None


class ModelStep(Step):
    """Модель выбранной фирмы. На кнопке имя и цена остатка."""

    @property
    def key(self) -> str:
        return "model"

    def question(self, selection: Selection, items: list[StockItem]) -> str:
        if not items:
            return empty_text(selection.section)
        brand = items[0].brand_name
        title = join_visible([_category_label(selection, items), brand])
        return _sentence(title, "Какая модель?")

    def options(self, items: list[StockItem]) -> list[Option]:
        """Имя модели и цена свободных партий: сумма или «от» минимума.

        Порядок — имя без учёта регистра, затем id. Цена на порядок не влияет.
        """
        bounds: dict[int, tuple[str, int, int]] = {}
        for item in items:
            if item.free <= 0:
                continue
            name = display_name(
                item.model_name,
                fallback=display_name(item.brand_name, "Без названия"),
            )
            current = bounds.get(item.model_id)
            if current is None:
                bounds[item.model_id] = (name, item.price, item.price)
                continue
            kept, low, high = current
            bounds[item.model_id] = (kept, min(low, item.price), max(high, item.price))

        ranked = sorted(bounds.items(), key=lambda pair: (pair[1][0].casefold(), pair[0]))
        return [
            Option(model_id, _model_title(name, low, high))
            for model_id, (name, low, high) in ranked
        ]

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
        ask = _ASK.get(self.attr_name, f"{self.attr_name}?")
        return _sentence(_picked_title(items[0], selection), ask)

    def options(self, items: list[StockItem]) -> list[Option]:
        rows = _group(items, self._value)
        return self._options(rows)

    def is_done(self, selection: Selection) -> bool:
        return any(attr_id == self.attr_id for attr_id, _value_id in selection.picked)

    def sort_key(self, option: Option) -> tuple:
        if self.attr_name == "Флекс":
            number = _flex_number(option.title)
            if number is not None:
                return (0, number, option.id)
            return (1, option.title.casefold(), option.id)
        return (option.title.casefold(), option.id)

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
        title = _picked_title(items[0], selection)
        ask = "Сколько клюшек?" if selection.section == "sticks" else "Сколько?"
        return _sentence(title, ask)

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
