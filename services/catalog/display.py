"""Имена витрины без служебного «Стандарт»."""

from __future__ import annotations

from collections.abc import Iterable

from services.import_schema import STANDARD

_PLACEHOLDERS = frozenset({STANDARD.casefold(), "standard"})


def is_standard(value: str | None) -> bool:
    """Пустое значение и «Стандарт» / «standard» без учёта регистра."""
    if value is None:
        return True
    folded = value.strip().casefold()
    return folded == "" or folded in _PLACEHOLDERS


def display_name(value: str | None, fallback: str = "") -> str:
    """Имя для покупателя и персонала. Служебное значение заменяется на fallback."""
    if value is None or is_standard(value):
        return fallback
    return value.strip()


def join_visible(parts: Iterable[str | None], sep: str = " · ") -> str:
    """Склеивает видимые имена, пропуская пустые и «Стандарт»."""
    visible = [display_name(part) for part in parts]
    return sep.join(name for name in visible if name)
