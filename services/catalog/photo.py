"""Когда на шаге витрины показывать фото."""

from __future__ import annotations

from collections.abc import Sequence

from services.catalog.selection import Selection
from services.catalog.stock import StockItem

_COLOR = "Цвет"


def photos_for(items: Sequence[StockItem], selection: Selection) -> tuple[str, ...]:
    """Все фото первой подходящей позиции.

    Модель не выбрана — пустой кортеж. Больше одного «Цвет» у модели и цвет ещё
    не выбран — тоже пусто. Иначе photo_file_ids первой позиции под выбор,
    у которой фото есть.
    """
    if not _photos_visible(items, selection):
        return ()
    for item in items:
        if selection.matches(item) and item.photo_file_ids:
            return item.photo_file_ids
    return ()


def photo_for(items: list[StockItem], selection: Selection) -> str | None:
    """Первое фото позиций под выбор.

    Модель не выбрана — None. Больше одного «Цвет» у модели и цвет ещё
    не выбран — тоже None. Иначе первое фото подходящих позиций.
    """
    photos = photos_for(items, selection)
    return photos[0] if photos else None


def _photos_visible(items: Sequence[StockItem], selection: Selection) -> bool:
    """Модель выбрана, и при нескольких цветах выбран цвет."""
    if selection.model_id is None:
        return False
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
            return False
    return True
