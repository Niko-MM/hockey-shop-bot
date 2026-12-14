"""Комбинация карточки: видимые поля, сборка, переключение и лимит штук.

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


@dataclass(frozen=True)
class Switched:
    """Новая комбинация и поля, которые подобрались сами.

    changed — сменившиеся поля, кроме нажатого, в порядке раздела.
    """

    config: Config
    changed: tuple[FieldSpec, ...]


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


def switch(
    items: list[StockItem],
    fields: Sequence[FieldSpec],
    config: Config,
    attr_id: int,
    value_id: int,
    max_qty: int | None,
) -> Switched | None:
    """Ставит значение поля и подбирает остальные по ближайшей комбинации.

    None — среди свободных партий модели этого value_id в поле нет.
    Иначе из партий с этим значением берётся комбинация, где совпали более
    ранние поля. При равном счёте — меньшая по порядку значений. qty сжимается
    до остатка. Нажатое поле в changed не входит.
    """
    own = model_items(items, config.model_id)
    pool = [item for item in own if _has_value(item, attr_id, value_id)]
    if not pool:
        return None
    return _switched(pool, own, fields, config, max_qty, skip_attr_id=attr_id)


def refresh(
    items: list[StockItem],
    fields: Sequence[FieldSpec],
    config: Config,
    max_qty: int | None,
) -> Switched | None:
    """Сверяет комбинацию со свободным остатком модели.

    Нет свободных партий — None. Текущая связка ещё есть — те же поля,
    qty сжимается, changed пуст. Иначе ближайшая комбинация без
    зафиксированного поля, changed — что сменилось.
    """
    own = model_items(items, config.model_id)
    if not own:
        return None
    if matched(own, config):
        return Switched(
            config=Config(
                model_id=config.model_id,
                picked=dict(config.picked),
                qty=_clamp_qty(own, config, max_qty),
            ),
            changed=(),
        )
    return _switched(own, own, fields, config, max_qty, skip_attr_id=None)


def step_qty(
    items: list[StockItem],
    config: Config,
    delta: int,
    max_qty: int | None,
) -> tuple[Config, bool]:
    """Сдвигает qty на delta и держит его в пределах от 1 до limit.

    Второй элемент истинен, когда количество не изменилось: упёрлись в границу.
    В этом случае возвращается тот же объект config.
    """
    hi = limit(model_items(items, config.model_id), config, max_qty)
    if hi < 1:
        return (config, True)
    new_qty = min(max(config.qty + delta, 1), hi)
    if new_qty == config.qty:
        return (config, True)
    return (
        Config(model_id=config.model_id, picked=dict(config.picked), qty=new_qty),
        False,
    )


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


def _switched(
    pool: list[StockItem],
    scope: list[StockItem],
    fields: Sequence[FieldSpec],
    config: Config,
    max_qty: int | None,
    skip_attr_id: int | None,
) -> Switched:
    """Собирает Switched из ближайшей комбинации pool. limit считается по scope."""
    shown = present_fields(pool, fields)
    best = _best_combo(pool, shown, config.picked, skip_attr_id)
    picked = {
        field.attr_id: value_id
        for field, value_id in zip(shown, best)
        if value_id is not None
    }
    draft = Config(model_id=config.model_id, picked=picked, qty=config.qty)
    changed = tuple(
        field
        for field, value_id in zip(shown, best)
        if field.attr_id != skip_attr_id and value_id != config.picked.get(field.attr_id)
    )
    return Switched(
        config=Config(
            model_id=config.model_id,
            picked=picked,
            qty=_clamp_qty(scope, draft, max_qty),
        ),
        changed=changed,
    )


def _clamp_qty(items: list[StockItem], config: Config, max_qty: int | None) -> int:
    return max(1, min(config.qty, limit(items, config, max_qty)))


def _combinations(
    items: list[StockItem], fields: Sequence[FieldSpec]
) -> list[tuple[int | None, ...]]:
    seen: set[tuple[int | None, ...]] = set()
    combos: list[tuple[int | None, ...]] = []
    for item in items:
        combo = tuple(_slot_value(item, field.attr_id) for field in fields)
        if combo in seen:
            continue
        seen.add(combo)
        combos.append(combo)
    return combos


def _slot_value(item: StockItem, attr_id: int) -> int | None:
    slot = item.values.get(attr_id)
    if slot is None:
        return None
    return slot[0]


def _raws(items: list[StockItem]) -> dict[int, dict[int, str]]:
    found: dict[int, dict[int, str]] = {}
    for item in items:
        for attr_id, (value_id, _name, raw) in item.values.items():
            found.setdefault(attr_id, {}).setdefault(value_id, raw)
    return found


def _best_combo(
    items: list[StockItem],
    fields: Sequence[FieldSpec],
    picked: dict[int, int],
    skip_attr_id: int | None,
) -> tuple[int | None, ...]:
    """Максимум совпадений с текущими полями. Раннее поле — старший разряд.

    Кортеж True/False сравнивается лексикографически, поэтому раннее поле
    перевешивает поздние. При равном счёте — меньший порядок значений.
    """
    combos = _combinations(items, fields)
    raws = _raws(items)

    def score(combo: tuple[int | None, ...]) -> tuple[bool, ...]:
        return tuple(
            value_id == picked.get(field.attr_id)
            for field, value_id in zip(fields, combo)
            if field.attr_id != skip_attr_id
        )

    def order(combo: tuple[int | None, ...]) -> tuple[tuple, ...]:
        return tuple(_option_order(field, value_id, raws) for field, value_id in zip(fields, combo))

    top = max(score(combo) for combo in combos)
    return min((combo for combo in combos if score(combo) == top), key=order)


def _option_order(
    field: FieldSpec, value_id: int | None, raws: dict[int, dict[int, str]]
) -> tuple:
    """Нет поля — пустой ключ: он меньше любого значения и не смешивает типы в сравнении."""
    if value_id is None:
        return ()
    return (value_sort_key(field.name, raws[field.attr_id][value_id], value_id),)
