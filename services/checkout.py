"""Тексты оформления заявки: проверка, подпись после брони, шаблон доставки."""

from __future__ import annotations

import html
from collections.abc import Sequence

from config import settings

_CAPTION_LIMIT = 1024


class CheckoutText:
    """HTML покупателю. Чужой текст экранируется, инструкция в подписи не режется."""

    @staticmethod
    def confirm(body: str) -> str:
        text = html.escape(body.strip())
        if not text:
            return "Проверьте заявку\n\nПодтвердить?"
        return f"Проверьте заявку\n\n{text}\n\nПодтвердить?"

    @staticmethod
    def accepted_caption(head_lines: Sequence[str], order_no: int | str) -> str:
        instruction = _instruction()
        title = f"Заявка №{html.escape(str(order_no))} принята"
        tail = f"\n\n{instruction}"
        room = _CAPTION_LIMIT - len(title) - len("\n\n") - len(tail)
        body = _clip("\n".join(html.escape(line.strip()) for line in head_lines).strip(), room)
        if body:
            return f"{title}\n\n{body}{tail}"
        return f"{title}{tail}"

    @staticmethod
    def template(order_label: str) -> str:
        text = "\n".join(
            [
                f"Заказ: {order_label.strip()}",
                "Способ доставки (СДЭК / Почта России):",
                "Адрес отделения:",
                "ФИО получателя:",
                "Телефон:",
            ]
        )
        return f"<pre>{html.escape(text)}</pre>"


def _contact() -> str:
    nick = settings.seller_chat.strip().lstrip("@")
    return f"@{nick}" if nick else "админу"


def _instruction() -> str:
    return "\n".join(
        [
            "👇 <b>Как оформить заказ:</b>",
            "1. Скопируйте шаблон из следующего сообщения.",
            f"2. Заполните свои данные и отправьте менеджеру: {html.escape(_contact())}",
        ]
    )


def _clip(text: str, room: int) -> str:
    if room <= 0 or not text:
        return ""
    if len(text) <= room:
        return text
    cut = text[:room].rstrip()
    amp = cut.rfind("&")
    if amp != -1 and ";" not in cut[amp:]:
        cut = cut[:amp].rstrip()
    return cut
