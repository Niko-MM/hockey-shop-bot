"""Колбэк и клавиатура карточки-конфигуратора."""

import logging

from keyboards.callbacks import CfgCB
from keyboards.catalog import configurator_keyboard
from services.catalog.config_card import ConfigCard, FieldRow, ValueButton
from services.catalog.sections import FieldSpec
from utils.money import format_money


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


def _card(
    rows: tuple[FieldRow, ...],
    *,
    qty: int = 1,
    limit: int = 1,
    total: int = 7000,
) -> ConfigCard:
    return ConfigCard(
        text="CCM · JetSpeed",
        summary="сводка",
        photo=None,
        rows=rows,
        qty=qty,
        limit=limit,
        total=total,
    )


def _field(attr_id: int, *buttons: tuple[int, str, bool]) -> FieldRow:
    return FieldRow(
        FieldSpec(attr_id, "Поле"),
        tuple(ValueButton(value_id, title, active) for value_id, title, active in buttons),
    )


def _values(attr_id: int, count: int, *, active: int) -> FieldRow:
    return FieldRow(
        FieldSpec(attr_id, "Поле"),
        tuple(
            ValueButton(index, f"v{index}", index == active)
            for index in range(1, count + 1)
        ),
    )


def _texts(markup) -> list[list[str]]:
    return [[button.text for button in row] for row in markup.inline_keyboard]


def _callbacks(markup) -> list[CfgCB]:
    unpacked: list[CfgCB] = []
    for row in markup.inline_keyboard:
        for button in row:
            assert isinstance(button.callback_data, str)
            unpacked.append(CfgCB.unpack(button.callback_data))
    return unpacked


def test_two_values_stay_on_one_row():
    """Два варианта поля — один ряд, и ряды разных полей не склеиваются.

    Галочка только у активной кнопки. При limit == 1 ряда количества нет,
    без back нет «Назад». Бронь показывает сумму, во всех колбэках v=version.
    """
    card = _card(
        (
            _field(12, (34, "70", True), (35, "77", False)),
            _field(3, (32, "Красный", False), (33, "Синий", True)),
        ),
        total=7000,
    )
    markup = configurator_keyboard(card, 2, back=False)

    assert _texts(markup) == [
        ["✅ 70", "77"],
        ["Красный", "✅ Синий"],
        [f"✅ Забронировать · {format_money(7000)}"],
    ]
    data = _callbacks(markup)
    assert data[0] == CfgCB(action="attr", attr=12, value=34, v=2)
    assert data[1] == CfgCB(action="attr", attr=12, value=35, v=2)
    assert data[2] == CfgCB(action="attr", attr=3, value=32, v=2)
    assert data[3] == CfgCB(action="attr", attr=3, value=33, v=2)
    assert data[4] == CfgCB(action="buy", v=2)
    assert {item.v for item in data} == {2}


def test_seven_values_wrap_into_rows_of_three():
    """Семь вариантов — ряды 3+3+1. Галочка остаётся только у активного."""
    markup = configurator_keyboard(_card((_values(8, 7, active=5),)), 9, back=False)

    assert _texts(markup)[:3] == [
        ["v1", "v2", "v3"],
        ["v4", "✅ v5", "v6"],
        ["v7"],
    ]
    assert [len(row) for row in markup.inline_keyboard[:3]] == [3, 3, 1]
    data = _callbacks(markup)
    assert data[4] == CfgCB(action="attr", attr=8, value=5, v=9)
    assert {item.v for item in data} == {9}


def test_four_values_stay_together_and_the_fifth_wraps():
    """Четыре значения ещё один ряд. Пять уже раскладываются по три: 3+2."""
    four = configurator_keyboard(_card((_values(1, 4, active=1),)), 1, back=False)
    five = configurator_keyboard(_card((_values(1, 5, active=1),)), 1, back=False)

    assert [len(row) for row in four.inline_keyboard[:-1]] == [4]
    assert [len(row) for row in five.inline_keyboard[:-1]] == [3, 2]


def test_quantity_and_back_rows_carry_the_version():
    """При limit > 1 есть − / количество / +. «Назад» появляется вместе с back.

    У минуса, количества, плюса, брони и «Назад» в колбэке одна и та же версия.
    """
    card = _card((), qty=2, limit=3, total=14000)
    markup = configurator_keyboard(card, 6, back=True)

    assert _texts(markup) == [
        ["−", "2 шт", "+"],
        [f"✅ Забронировать · {format_money(14000)}"],
        ["« Назад"],
    ]
    assert [(item.action, item.v) for item in _callbacks(markup)] == [
        ("dec", 6),
        ("noop", 6),
        ("inc", 6),
        ("buy", 6),
        ("back", 6),
    ]


def test_field_buttons_stop_at_thirty(caplog):
    """31 значение: в клавиатуре первые 30, в лог уходит предупреждение.

    Ровно 30 значений помещаются целиком и предупреждения не дают.
    """
    overflow = _card((_values(9, 31, active=1),))
    with caplog.at_level(logging.WARNING, logger="keyboards.catalog"):
        markup = configurator_keyboard(overflow, 4, back=False)

    value_rows = markup.inline_keyboard[:-1]
    flat = [button for row in value_rows for button in row]
    assert [len(row) for row in value_rows] == [3] * 10
    assert len(flat) == 30
    assert flat[0].text == "✅ v1"
    values = [item.value for item in _callbacks(markup) if item.action == "attr"]
    assert values == list(range(1, 31))
    assert any(
        record.message == "Поле 9: 31 вариантов, в кнопки войдут первые 30"
        for record in caplog.records
    )

    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="keyboards.catalog"):
        exact = configurator_keyboard(_card((_values(9, 30, active=1),)), 4, back=False)
    assert len([button for row in exact.inline_keyboard[:-1] for button in row]) == 30
    assert caplog.records == []
