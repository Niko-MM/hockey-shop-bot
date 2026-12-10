"""Разделы витрины: порядок вопросов и сколько штук можно взять за раз.

Поля «Формы» приходят из CategoryAttribute по position, их список не зашит.
У клюшек поля фиксированы: хват, цвет, флекс, загиб.
Вратарские — отдельная строка-заглушка, товара там нет.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

from services.catalog.steps import (
    SECTION_TITLES,
    AttributeStep,
    BrandStep,
    CategoryStep,
    ModelStep,
    QtyStep,
    Step,
)

# Имена и порядок. id полей берём из категории «Клюшки», не из констант.
STICK_ATTRIBUTE_NAMES = ("Хват", "Цвет", "Флекс", "Загиб")

# Отдельная строка на экране фирм. Bauer и CCM — подписи кнопок, не бренды каталога.
GOALIE_STUB = "Вратарские клюшки"
GOALIE_BRANDS = ("Bauer", "CCM")


class CategoryField(Protocol):
    """Поле категории: id, имя и position, как у CategoryAttribute."""

    id: int
    name: str
    position: int


@dataclass(frozen=True)
class SectionSpec:
    """Готовый раздел: заголовок, шаги по порядку и потолок количества.

    goalie_stub заполнен только у клюшек.
    max_qty is None — штук можно взять столько, сколько свободно.
    """

    section: str
    title: str
    steps: tuple[Step, ...]
    max_qty: int | None
    goalie_stub: str | None = None


def sticks_spec(attributes: Sequence[CategoryField]) -> SectionSpec:
    """Клюшки: фирма, модель, хват, цвет, флекс, загиб, количество до 3."""
    return _spec(
        "sticks",
        _stick_steps(attributes),
        max_qty=3,
        goalie_stub=GOALIE_STUB,
    )


def gear_spec(attributes: Sequence[CategoryField]) -> SectionSpec:
    """Форма: категория, фирма, модель, поля этой категории по position, 1 штука."""
    ordered = sorted(attributes, key=lambda attr: (attr.position, attr.id))
    steps: list[Step] = [
        CategoryStep(),
        BrandStep(),
        ModelStep(),
        *[AttributeStep(attr.id, attr.name) for attr in ordered],
        QtyStep(1),
    ]
    return _spec("gear", steps, max_qty=1)


def accessories_spec() -> SectionSpec:
    """Аксессуары: фирма, модель, количество по остатку. Полей у листа нет."""
    steps: list[Step] = [BrandStep(), ModelStep(), QtyStep(None)]
    return _spec("accessories", steps, max_qty=None)


def section_spec(section: str, attributes: Sequence[CategoryField] = ()) -> SectionSpec:
    """Собирает раздел. Для формы и клюшек attributes — поля выбранной категории."""
    if section == "sticks":
        return sticks_spec(attributes)
    if section == "gear":
        return gear_spec(attributes)
    if section == "accessories":
        return accessories_spec()
    raise ValueError(f"Неизвестный раздел: {section}")


def goalie_stub_text(brand: str) -> str:
    """Экран вратарской фирмы. Остатка нет, это пока заглушка."""
    return f"{GOALIE_STUB} · {brand}.\n\nПока нет."


def _spec(
    section: str,
    steps: list[Step],
    *,
    max_qty: int | None,
    goalie_stub: str | None = None,
) -> SectionSpec:
    return SectionSpec(
        section=section,
        title=SECTION_TITLES[section],
        steps=tuple(steps),
        max_qty=max_qty,
        goalie_stub=goalie_stub,
    )


def _stick_steps(attributes: Sequence[CategoryField]) -> list[Step]:
    by_name = {attr.name: attr for attr in attributes}
    fields = [
        AttributeStep(by_name[name].id, by_name[name].name)
        for name in STICK_ATTRIBUTE_NAMES
        if name in by_name
    ]
    return [BrandStep(), ModelStep(), *fields, QtyStep(3)]
