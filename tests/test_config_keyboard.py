"""Колбэк карточки-конфигуратора: pack/unpack и лимит Telegram в 64 байта."""

from keyboards.callbacks import CfgCB


def test_cfg_pack_unpack_roundtrip():
    """Собранный колбэк разбирается в те же action, attr, value и v."""
    original = CfgCB(action="attr", attr=12, value=34, v=2)
    assert CfgCB.unpack(original.pack()) == original

    defaults = CfgCB(action="back")
    assert CfgCB.unpack(defaults.pack()) == CfgCB(action="back", attr=0, value=0, v=0)


def test_cfg_pack_fits_telegram_limit():
    """Крупные id всё ещё короче лимита callback_data."""
    packed = CfgCB(action="noop", attr=99999, value=9999999, v=99999).pack()
    assert len(packed.encode()) <= 64
    assert CfgCB.unpack(packed) == CfgCB(action="noop", attr=99999, value=9999999, v=99999)
