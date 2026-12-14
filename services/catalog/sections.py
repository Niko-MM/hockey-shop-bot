"""Разделы витрины: порядок вопросов и сколько штук можно взять за раз.

Поля «Формы» и «Аксессуаров» приходят из CategoryAttribute по position, их список не зашит.
У клюшек сначала категория, поля фиксированы: хват, загиб, флекс, цвет.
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
STICK_ATTRIBUTE_NAMES = ("Хват", "Загиб", "Флекс", "Цвет")


class CategoryField(Protocol):
    """Поле категории: id, имя и position, как у CategoryAttribute."""

    id: int
    name: str
    position: int


@dataclass(frozen=True)
class FieldSpec:
    """Поле раздела для конфигуратора: id атрибута категории и имя."""

    attr_id: int
    name: str


@dataclass(frozen=True)
class SectionSpec:
    """Готовый раздел: заголовок, шаги по порядку и потолок количества.

    max_qty is None — штук можно взять столько, сколько свободно.
    fields — те же AttributeStep данными, в том же порядке.
    """

    section: str
    title: str
    steps: tuple[Step, ...]
    max_qty: int | None
    fields: tuple[FieldSpec, ...] = ()

    @property
    def nav_steps(self) -> tuple[Step, ...]:
        """Шаги навигации: от начала до ModelStep включительно."""
        for index, step in enumerate(self.steps):
            if isinstance(step, ModelStep):
                return self.steps[: index + 1]
        return ()


def sticks_spec(attributes: Sequence[CategoryField]) -> SectionSpec:
    """Клюшки: категория, фирма, модель, хват, загиб, флекс, цвет, количество до 3."""
    return _spec("sticks", _stick_steps(attributes), max_qty=3)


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


def accessories_spec(attributes: Sequence[CategoryField]) -> SectionSpec:
    """Аксессуары: категория, фирма, модель, поля этой категории по position, количество до 5."""
    ordered = sorted(attributes, key=lambda attr: (attr.position, attr.id))
    steps: list[Step] = [
        CategoryStep(),
        BrandStep(),
        ModelStep(),
        *[AttributeStep(attr.id, attr.name) for attr in ordered],
        QtyStep(5),
    ]
    return _spec("accessories", steps, max_qty=5)


def section_spec(section: str, attributes: Sequence[CategoryField] = ()) -> SectionSpec:
    """Собирает раздел. Для формы, аксессуаров и клюшек attributes — поля выбранной категории."""
    if section == "sticks":
        return sticks_spec(attributes)
    if section == "gear":
        return gear_spec(attributes)
    if section == "accessories":
        return accessories_spec(attributes)
    raise ValueError(f"Неизвестный раздел: {section}")


def _spec(
    section: str,
    steps: list[Step],
    *,
    max_qty: int | None,
) -> SectionSpec:
    fields = tuple(
        FieldSpec(step.attr_id, step.attr_name)
        for step in steps
        if isinstance(step, AttributeStep)
    )
    return SectionSpec(
        section=section,
        title=SECTION_TITLES[section],
        steps=tuple(steps),
        max_qty=max_qty,
        fields=fields,
    )


def _stick_steps(attributes: Sequence[CategoryField]) -> list[Step]:
    by_name = {attr.name: attr for attr in attributes}
    fields = [
        AttributeStep(by_name[name].id, by_name[name].name)
        for name in STICK_ATTRIBUTE_NAMES
        if name in by_name
    ]
    return [CategoryStep(), BrandStep(), ModelStep(), *fields, QtyStep(3)]
