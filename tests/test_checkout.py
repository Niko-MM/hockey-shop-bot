from config import settings
from services.checkout import CheckoutText

_INSTRUCTION = "\n".join(
    [
        "👇 <b>Как оформить заказ:</b>",
        "1. Скопируйте шаблон из следующего сообщения.",
        "2. Заполните свои данные и отправьте менеджеру: {contact}",
    ]
)


def test_accepted_caption_cuts_description_keeps_instruction(monkeypatch):
    """Длинное описание режется под 1024, инструкция остаётся целиком."""
    monkeypatch.setattr(settings, "seller_chat", "maxim")
    caption = CheckoutText.accepted_caption(["Bauer · Vapor", "A" * 5000], "#0012")
    instruction = _INSTRUCTION.format(contact="@maxim")
    assert len(caption) <= 1024
    assert caption.startswith("Заявка #0012 принята\n\nBauer · Vapor\n")
    assert caption.endswith(instruction)
    assert "A" * 2000 not in caption
    assert "№" not in caption


def test_checkout_text_escapes_markup(monkeypatch):
    """<b> и & в теле подписи и в шаблоне становятся сущностями, инструкция остаётся."""
    monkeypatch.setattr(settings, "seller_chat", "a<b&c")
    caption = CheckoutText.accepted_caption(
        ["Клюшка <b> & co", "цена < 100 & > 10"],
        "#1<2&3",
    )
    assert "Заявка #1&lt;2&amp;3 принята" in caption
    assert "Клюшка &lt;b&gt; &amp; co" in caption
    assert "цена &lt; 100 &amp; &gt; 10" in caption
    instruction = _INSTRUCTION.format(contact="@a&lt;b&amp;c")
    assert caption.endswith(instruction)
    assert "<b>Как оформить заказ:</b>" in caption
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
    assert caption.startswith("Заявка #0007 принята")
    assert caption.endswith(_INSTRUCTION.format(contact="админу"))
    assert "@" not in caption
    assert "№" not in caption
