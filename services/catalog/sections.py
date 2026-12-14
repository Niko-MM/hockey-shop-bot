"""Разделы витрины: навигация, поля конфигуратора и сколько штук можно взять за раз.

Шаги во всех разделах одни: категория, фирма, модель. Поля конфигуратор берёт из fields.
У «Формы» и «Аксессуаров» fields приходят из CategoryAttribute по position, список не зашит.
У клюшек поля фиксированы: хват, загиб, флекс, цвет.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

from services.catalog.steps import (
    SECTION_TITLES,
    BrandStep,
    CategoryStep,
    ModelStep,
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
    """Готовый раздел: заголовок, шаги навигации, потолок количества и поля.

    steps — категория, фирма, модель. max_qty is None — штук можно взять столько,
    сколько свободно. fields — поля конфигуратора в порядке раздела.
    """

    section: str
    title: str
    steps: tuple[Step, ...]
    max_qty: int | None
    fields: tuple[FieldSpec, ...] = ()

    @property
    def nav_steps(self) -> tuple[Step, ...]:
        """Шаги навигации. Совпадают со steps."""
        return self.steps


def sticks_spec(attributes: Sequence[CategoryField]) -> SectionSpec:
    """Клюшки: категория, фирма, модель; поля хват, загиб, флекс, цвет; до 3 штук."""
    return _spec("sticks", _stick_fields(attributes), max_qty=3)


def gear_spec(attributes: Sequence[CategoryField]) -> SectionSpec:
    """Форма: категория, фирма, модель; поля этой категории по position; 1 штука."""
    return _spec("gear", _fields_by_position(attributes), max_qty=1)


def accessories_spec(attributes: Sequence[CategoryField]) -> SectionSpec:
    """Аксессуары: категория, фирма, модель; поля этой категории по position; до 5 штук."""
    return _spec("accessories", _fields_by_position(attributes), max_qty=5)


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
    fields: Sequence[FieldSpec],
    *,
    max_qty: int | None,
) -> SectionSpec:
    return SectionSpec(
        section=section,
        title=SECTION_TITLES[section],
        steps=(CategoryStep(), BrandStep(), ModelStep()),
        max_qty=max_qty,
        fields=tuple(fields),
    )


def _stick_fields(attributes: Sequence[CategoryField]) -> list[FieldSpec]:
    by_name = {attr.name: attr for attr in attributes}
    return [
        FieldSpec(by_name[name].id, by_name[name].name)
        for name in STICK_ATTRIBUTE_NAMES
        if name in by_name
    ]


def _fields_by_position(attributes: Sequence[CategoryField]) -> list[FieldSpec]:
    ordered = sorted(attributes, key=lambda attr: (attr.position, attr.id))
    return [FieldSpec(attr.id, attr.name) for attr in ordered]
