"""Хелперы карточки б/у: цена и поля описания, список фото, текст сохранения."""

from __future__ import annotations

import re
from decimal import Decimal

from services.order_code import order_code
from utils.money import format_money

ALBUM_LIMIT = 10
DESCRIPTION_LIMIT = 900   # подпись к фото в Telegram — до 1024 символов, нужен запас под шапку


def price_from_description(text: str) -> Decimal | None:
    """Первая строка «Цена»: цифры значения, либо None если их нет или число равно 0."""
    raw = field_from_description(text, "Цена")
    if raw is None:
        return None
    digits = re.sub(r"\D", "", raw)
    if not digits:
        return None
    value = Decimal(digits)
    if value == 0:
        return None
    return value


def field_from_description(text: str, name: str) -> str | None:
    """Значение строки «имя: …» без учёта регистра, обрезанное по краям; пустое — None."""
    match = re.search(
        rf"^[^\S\n]*{re.escape(name)}[^\S\n]*:[^\S\n]*(.*)$",
        text,
        re.IGNORECASE | re.MULTILINE,
    )
    if match is None:
        return None
    value = match.group(1).strip()
    return value or None


def merge_photos(existing: list[str], new: list[str], limit: int = ALBUM_LIMIT) -> list[str]:
    """Дописывает новые фото без дублей и пустых строк, сохраняя порядок и потолок limit."""
    merged = [photo_id for photo_id in existing if photo_id][:limit]
    seen = set(merged)
    for photo_id in new:
        if len(merged) >= limit:
            break
        if not photo_id or photo_id in seen:
            continue
        seen.add(photo_id)
        merged.append(photo_id)
    return merged


def saved_card_text(
    *,
    stick_id: int,
    kind_label: str,
    grip_label: str,
    description: str,
    price: Decimal | None,
    photo_count: int,
) -> str:
    """Подтверждение сохранения: код, тип и хват, фирма, цена и сколько фото."""
    lines = [
        f"✅ Клюшка {order_code(stick_id)} добавлена в карусель",
        "",
        f"{kind_label} · {grip_label.lower()} хват",
    ]
    firm = field_from_description(description, "Фирма")
    if firm is not None:
        lines.append(f"Фирма: {firm}")
    price_text = "не указана" if price is None else format_money(price)
    lines.append(f"💰 Цена: {price_text}")
    lines.append(f"📷 Фото: {photo_count} шт.")
    return "\n".join(lines)
