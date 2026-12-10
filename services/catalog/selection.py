"""Выбор покупателя в разделе: что уже нажато и какой остаток под это подходит."""

from __future__ import annotations

from dataclasses import dataclass, field

from services.catalog.stock import StockItem

# Порядок вопросов. Поле категории — между моделью и количеством.
_RANK = {"category": 0, "brand": 1, "model": 2, "qty": 4}


def _canonical(step_key: str) -> str:
    if step_key in _RANK:
        return step_key
    if step_key.startswith("attr:"):
        raw = step_key.removeprefix("attr:")
        if raw.isdigit():
            return f"attr:{int(raw)}"
    raise ValueError(f"Неизвестный шаг: {step_key}")


def _rank(step_key: str) -> int:
    if step_key.startswith("attr:"):
        return 3
    return _RANK[step_key]


@dataclass
class Selection:
    """Текущий выбор в разделе витрины.

    picked — пары (id поля, id значения) в порядке вопросов.
    auto — ключи шагов, которые выбраны сами: вариант был один.
    Ключи: category, brand, model, qty и attr:<id поля>.
    """

    section: str
    category_id: int | None = None
    brand_id: int | None = None
    model_id: int | None = None
    picked: list[tuple[int, int]] = field(default_factory=list)
    auto: set[str] = field(default_factory=set)
    qty: int = 0

    def to_state(self) -> dict:
        """Снимок для FSM. Только списки, строки, числа и None — без set и tuple."""
        return {
            "section": self.section,
            "category_id": self.category_id,
            "brand_id": self.brand_id,
            "model_id": self.model_id,
            "picked": [[attr_id, value_id] for attr_id, value_id in self.picked],
            "auto": sorted(self.auto),
            "qty": self.qty,
        }

    @classmethod
    def from_state(cls, state: dict) -> Selection:
        """Собирает выбор из снимка to_state."""
        category_id = state.get("category_id")
        brand_id = state.get("brand_id")
        model_id = state.get("model_id")
        return cls(
            section=str(state["section"]),
            category_id=None if category_id is None else int(category_id),
            brand_id=None if brand_id is None else int(brand_id),
            model_id=None if model_id is None else int(model_id),
            picked=[
                (int(attr_id), int(value_id))
                for attr_id, value_id in state.get("picked") or []
            ],
            auto={str(key) for key in state.get("auto") or []},
            qty=int(state.get("qty") or 0),
        )

    def matches(self, item: StockItem) -> bool:
        """Позиция подходит под уже выбранные категорию, фирму, модель и поля.

        Пустое поле выбора ничего не отсекает. Количество на совпадение не влияет.
        """
        if self.category_id is not None and item.category_id != self.category_id:
            return False
        if self.brand_id is not None and item.brand_id != self.brand_id:
            return False
        if self.model_id is not None and item.model_id != self.model_id:
            return False
        for attr_id, value_id in self.picked:
            slot = item.values.get(attr_id)
            if slot is None or slot[0] != value_id:
                return False
        return True

    def pick(self, step_key: str, value: int, auto: bool = False) -> None:
        """Записывает шаг и снимает всё, что было выбрано после него.

        auto=True — шаг выбран сам, потому что вариант был один.
        """
        step_key = _canonical(step_key)
        self._drop_from(step_key)
        self._write(step_key, value)
        if auto:
            self.auto.add(step_key)
        else:
            self.auto.discard(step_key)

    def back(self) -> None:
        """Снимает последний ручной шаг и автоматические шаги после него.

        Автоматические шаги до этого выбора остаются.
        Если ручных шагов не было, снимает весь выбор.
        """
        keys = self._keys()
        if not keys:
            return
        cut = 0
        for index in range(len(keys) - 1, -1, -1):
            if keys[index] not in self.auto:
                cut = index
                break
        self._clear(keys[cut:])

    def _keys(self) -> list[str]:
        keys: list[str] = []
        if self.category_id is not None:
            keys.append("category")
        if self.brand_id is not None:
            keys.append("brand")
        if self.model_id is not None:
            keys.append("model")
        keys.extend(f"attr:{attr_id}" for attr_id, _value_id in self.picked)
        if self.qty:
            keys.append("qty")
        return keys

    def _drop_from(self, step_key: str) -> None:
        keys = self._keys()
        if step_key in keys:
            self._clear(keys[keys.index(step_key) :])
            return
        rank = _rank(step_key)
        self._clear([key for key in keys if _rank(key) > rank])

    def _write(self, step_key: str, value: int) -> None:
        if step_key == "category":
            self.category_id = value
        elif step_key == "brand":
            self.brand_id = value
        elif step_key == "model":
            self.model_id = value
        elif step_key == "qty":
            self.qty = value
        else:
            self.picked.append((int(step_key.removeprefix("attr:")), value))

    def _clear(self, keys: list[str]) -> None:
        drop = set(keys)
        if "category" in drop:
            self.category_id = None
        if "brand" in drop:
            self.brand_id = None
        if "model" in drop:
            self.model_id = None
        if "qty" in drop:
            self.qty = 0
        self.picked = [pair for pair in self.picked if f"attr:{pair[0]}" not in drop]
        self.auto.difference_update(drop)
