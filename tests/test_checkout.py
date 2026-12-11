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
    caption = CheckoutText.accepted_caption(["Bauer · Vapor", "A" * 5000], 42)
    instruction = _INSTRUCTION.format(contact="@maxim")
    assert len(caption) <= 1024
    assert caption.startswith("Заявка №42 принята\n\nBauer · Vapor\n")
    assert caption.endswith(instruction)
    assert "A" * 2000 not in caption


def test_checkout_text_escapes_markup(monkeypatch):
    """< и & в заявке, подписи и шаблоне становятся сущностями."""
    monkeypatch.setattr(settings, "seller_chat", "a<b&c")
    caption = CheckoutText.accepted_caption(["<flex> & grip"], "1<2")
    assert "Заявка №1&lt;2 принята" in caption
    assert "&lt;flex&gt; &amp; grip" in caption
    assert caption.endswith(_INSTRUCTION.format(contact="@a&lt;b&amp;c"))
    plain = caption.replace("<b>", "").replace("</b>", "")
    assert "<" not in plain

    confirm = CheckoutText.confirm("цена < 100 & > 10")
    assert confirm == "Проверьте заявку\n\nцена &lt; 100 &amp; &gt; 10\n\nПодтвердить?"

    template = CheckoutText.template("Клюшка <b> & co")
    assert template == (
        "<pre>Заказ: Клюшка &lt;b&gt; &amp; co\n"
        "Способ доставки (СДЭК / Почта России):\n"
        "Адрес отделения:\n"
        "ФИО получателя:\n"
        "Телефон:</pre>"
    )


def test_accepted_caption_without_seller_says_admin(monkeypatch):
    """Пустой SELLER_CHAT — в инструкции «админу», без ника."""
    monkeypatch.setattr(settings, "seller_chat", "  ")
    caption = CheckoutText.accepted_caption(["Клюшка"], 7)
    assert caption.endswith(_INSTRUCTION.format(contact="админу"))
    assert "@" not in caption
