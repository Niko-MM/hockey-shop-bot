"""Пайплайн раздела: какой вопрос следующий и что снять по «Назад».

Остаток уже загружен. Пайплайн его только фильтрует и решает, спрашивать ли шаг.
Единственная кнопка выбирается сама и помечается в Selection.auto.
None — вопросы кончились, пора показать карточку товара.
"""

from __future__ import annotations

from services.catalog.sections import SectionSpec
from services.catalog.selection import Selection
from services.catalog.steps import AttributeStep, Step
from services.catalog.stock import StockItem


class Pipeline:
    """Проход по шагам одного SectionSpec. Сессию и клавиатуру не трогает."""

    def __init__(self, spec: SectionSpec) -> None:
        self.spec = spec

    def filter(self, items: list[StockItem], selection: Selection) -> list[StockItem]:
        """Позиции, которые подходят под уже нажатое. Количество само по себе не фильтрует."""
        return [item for item in items if selection.matches(item)]

    def next_step(self, items: list[StockItem], selection: Selection) -> Step | None:
        """Первый шаг, который ещё надо спросить.

        Одна кнопка — apply(..., auto=True) и дальше, покупателя не останавливаем.
        Поле без значений у текущего остатка пропускаем: это не пустая витрина,
        у этих позиций такого поля нет (как цвет, которого не завели).
        Пустые кнопки фирмы, модели или количества возвращаем как есть:
        вопрос шага в этом случае — «Пока нет».
        Все шаги пройдены — None, можно показывать карточку.
        """
        for step in self.spec.steps:
            if step.is_done(selection):
                continue
            options = step.options(self.filter(items, selection))
            if len(options) == 1:
                step.apply(selection, options[0].id, auto=True)
                continue
            if not options and isinstance(step, AttributeStep):
                continue
            return step
        return None

    def back(self, selection: Selection) -> None:
        """С карточки или вопроса — к последнему ручному шагу.

        Автоматические ответы после него снимаются, те что были раньше — остаются.
        """
        selection.back()
