"""Когда на шаге витрины показывать фото."""

from __future__ import annotations

from services.catalog.selection import Selection
from services.catalog.stock import StockItem

_COLOR = "Цвет"


def photo_for(items: list[StockItem], selection: Selection) -> str | None:
    """Первое фото позиций под выбор.

    Модель не выбрана — None. Больше одного «Цвет» у модели и цвет ещё
    не выбран — тоже None. Иначе фото подходящих позиций.
    """
    if selection.model_id is None:
        return None
    model_items = [item for item in items if item.model_id == selection.model_id]
    colors = {
        (attr_id, value_id)
        for item in model_items
        for attr_id, (value_id, name, _text) in item.values.items()
        if name == _COLOR
    }
    if len({value_id for _attr_id, value_id in colors}) > 1:
        color_attrs = {attr_id for attr_id, _value_id in colors}
        if not any(attr_id in color_attrs for attr_id, _value_id in selection.picked):
            return None
    matched = (item for item in items if selection.matches(item))
    return next((item.photo_file_id for item in matched if item.photo_file_id), None)
