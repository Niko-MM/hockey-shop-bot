from config import settings
from services.checkout import CheckoutText

_INSTRUCTION = "\n".join(
    [
        "❗️❗️❗️ <b>Заказ ещё не оформлен!</b> Чтобы мы отправили товар:",
        "1. Нажмите на шаблон в следующем сообщении, чтобы скопировать его.",
        "2. Заполните свои данные и отправьте менеджеру: {contact}",
        "",
        "⚠️ <b>Важно:</b> товар закреплён за вами на несколько часов. Если не написать менеджеру, бронь сгорит и товар вернётся в продажу.",
    ]
)
_CHOICE = "\n\n——————\n<b>Ваш выбор:</b>\n"


def _title(code: str) -> str:
    return f"<b>{code} — заполните данные и отправьте менеджеру ⏳</b>"


def test_accepted_caption_cuts_description_keeps_instruction(monkeypatch):
    """Длинное описание режется под 1024, заголовок и инструкция остаются целиком."""
    monkeypatch.setattr(settings, "seller_chat", "maxim")
    caption = CheckoutText.accepted_caption(["Bauer · Vapor", "A" * 5000], "#0012")
    instruction = _INSTRUCTION.format(contact="@maxim")
    title = _title("#0012")
    assert len(caption) <= 1024
    assert caption.splitlines()[0] == title
    assert caption.startswith(f"{title}\n\n{instruction}{_CHOICE}Bauer · Vapor\n")
    assert "Заказ ещё не оформлен!" in caption
    assert "несколько часов" in caption
    assert caption.index("Заказ ещё не оформлен!") < caption.index("Ваш выбор:")
    assert caption.index("несколько часов") < caption.index("Ваш выбор:")
    assert "A" * 2000 not in caption
    assert "№" not in caption


def test_checkout_text_escapes_markup(monkeypatch):
    """<b> и & в теле подписи и в шаблоне становятся сущностями, инструкция остаётся."""
    monkeypatch.setattr(settings, "seller_chat", "a<b&c")
    caption = CheckoutText.accepted_caption(
        ["Клюшка <b> & co", "цена < 100 & > 10"],
        "#1<2&3",
    )
    title = _title("#1&lt;2&amp;3")
    instruction = _INSTRUCTION.format(contact="@a&lt;b&amp;c")
    assert caption.startswith(f"{title}\n\n{instruction}{_CHOICE}")
    assert "Клюшка &lt;b&gt; &amp; co" in caption
    assert "цена &lt; 100 &amp; &gt; 10" in caption
    assert "<b>Заказ ещё не оформлен!</b>" in caption
    assert "<b>Важно:</b>" in caption
    assert "<b>Ваш выбор:</b>" in caption
    assert caption.index(instruction) < caption.index("Ваш выбор:")
    plain = caption.replace("<b>", "").replace("</b>", "")
    assert "<" not in plain
    assert "№" not in caption

    template = CheckoutText.template("#0012 · Клюшка <b> & co")
    assert template == (
        "<pre>Заказ: #0012 · Клюшка &lt;b&gt; &amp; co\n"
        "Способ доставки (СДЭК / Почта России):\n"
        "Адрес отделения:\n"
        "ФИО получателя:\n"
        "Телефон:</pre>"
    )
    assert "№" not in template


def test_accepted_caption_without_seller_says_admin(monkeypatch):
    """Пустой SELLER_CHAT — в инструкции «админу», без ника."""
    monkeypatch.setattr(settings, "seller_chat", "  ")
    caption = CheckoutText.accepted_caption(["Клюшка"], "#0007")
    title = _title("#0007")
    instruction = _INSTRUCTION.format(contact="админу")
    assert caption.splitlines()[0] == title
    assert caption.startswith(f"{title}\n\n{instruction}{_CHOICE}Клюшка")
    assert caption.endswith("Клюшка")
    assert "@" not in caption
    assert "№" not in caption


def test_accepted_caption_without_body_skips_choice(monkeypatch):
    """Пустой состав — блок «Ваш выбор» не выводится, инструкция остаётся."""
    monkeypatch.setattr(settings, "seller_chat", "maxim")
    caption = CheckoutText.accepted_caption(["  ", ""], "#0001")
    title = _title("#0001")
    instruction = _INSTRUCTION.format(contact="@maxim")
    assert caption == f"{title}\n\n{instruction}"
    assert "Ваш выбор" not in caption
    assert len(caption) <= 1024
