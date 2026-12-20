"""Тексты оформления заявки: подпись после брони и шаблон доставки."""

from __future__ import annotations

import html
from collections.abc import Sequence

from config import settings

_CAPTION_LIMIT = 1024


class CheckoutText:
    """HTML покупателю. Чужой текст экранируется, инструкция в подписи не режется."""

    @staticmethod
    def accepted_caption(head_lines: Sequence[str], code: str) -> str:
        title = f"<b>{html.escape(code)} — заполните данные и отправьте менеджеру ⏳</b>"
        instruction = _instruction()
        head = f"{title}\n\n{instruction}"
        choice = "\n\n——————\n<b>Ваш выбор:</b>\n"
        room = _CAPTION_LIMIT - len(head) - len(choice)
        body = _clip("\n".join(html.escape(line.strip()) for line in head_lines).strip(), room)
        if body:
            return f"{head}{choice}{body}"
        return head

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
            "❗️❗️❗️ <b>Заказ ещё не оформлен!</b> Чтобы мы отправили товар:",
            "1. Нажмите на шаблон в следующем сообщении, чтобы скопировать его.",
            f"2. Заполните свои данные и отправьте менеджеру: {html.escape(_contact())}",
            "",
            "⚠️ <b>Важно:</b> товар закреплён за вами на несколько часов. Если не написать менеджеру, бронь сгорит и товар вернётся в продажу.",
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
