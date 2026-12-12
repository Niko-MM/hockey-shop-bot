"""История импорта прайса: снимок после apply и откат партий."""

import json
from decimal import Decimal

import pytest
from sqlalchemy import func, select

from db.shop_models import Customer, ImportHistory, ReservationStatus, ShopBatch, ShopReservation
from services.import_history import ImportHistoryService
from tests.test_sheet_import import SHEET, _batch, _importer, _seed, _stock

pytestmark = pytest.mark.asyncio

_HEADER = "Фирма,Модель,Хват,Флекс,Загиб,Цвет,Количество,Цена продажи"

_SEED_STOCK = [
    ("Клюшки", "sticks", "Bauer", "Flylite", 4, 4, 12990),
    ("Клюшки", "sticks", "CCM", "Jetspeed", 3, 3, 15000),
    ("Шлемы", "gear", "Bauer", "Hyperlite", 2, 2, 14000),
]


def _sheet(*lines: str) -> str:
    return _HEADER + "\n" + "\n".join(lines) + "\n"


def _fly(qty: int, price: int = 12990) -> str:
    return f"Bauer,Flylite,левый,70,P92,белый,{qty},{price}"


def _jet(qty: int, price: int = 15000) -> str:
    return f"CCM,Jetspeed,правый,85,P28,чёрный,{qty},{price}"


def _warrior(qty: int, price: int = 8000) -> str:
    return f"Warrior,Alpha,правый,75,P28,чёрный,{qty},{price}"


async def _history_count(session) -> int:
    return int(await session.scalar(select(func.count()).select_from(ImportHistory)) or 0)


async def _only_history(session) -> ImportHistory:
    rows = list((await session.scalars(select(ImportHistory).order_by(ImportHistory.id))).all())
    assert len(rows) == 1
    return rows[0]


async def _reserve(session, batch: ShopBatch, quantity: int, status, telegram_id: int) -> ShopReservation:
    customer = Customer(telegram_id=telegram_id, name="Иван")
    session.add(customer)
    await session.flush()
    reservation = ShopReservation(
        batch_id=batch.id,
        customer_id=customer.id,
        quantity=quantity,
        unit_price=Decimal(batch.sell_price),
        status=status,
    )
    session.add(reservation)
    await session.flush()
    return reservation


def _reservation_snapshot(reservation: ShopReservation) -> tuple:
    return (
        reservation.batch_id,
        reservation.customer_id,
        reservation.quantity,
        str(reservation.status),
        int(Decimal(reservation.unit_price)),
    )


async def test_preview_does_not_record_history_apply_stores_snapshot(shop_session):
    city = await _seed(shop_session)
    fly = await _batch(shop_session, "Flylite")
    jet = await _batch(shop_session, "Jetspeed")
    fly_id = fly.id
    jet_id = jet.id

    await _importer(shop_session, city).preview(SHEET)

    assert await _history_count(shop_session) == 0
    # preview откатывает savepoint и вызывает expire_all: город надо прочитать заново.
    await shop_session.refresh(city)

    result = await _importer(shop_session, city).apply(SHEET, applied_by=424242)

    assert result.created_count == 1
    assert result.updated_count == 1
    assert result.zeroed_count == 1
    assert result.errors == []
    warrior = await _batch(shop_session, "Alpha")
    history = await _only_history(shop_session)
    assert history.applied_by == 424242
    assert history.sheet_name == "Клюшки"
    assert history.summary == "создано 1 / обновлено 1 / обнулено 1"
    assert history.reverted_at is None
    assert json.loads(history.snapshot_json) == {
        "created_batch_ids": [warrior.id],
        "updated_batches": [
            {"batch_id": fly_id, "old_qty": 4, "old_price": 12990},
            {"batch_id": jet_id, "old_qty": 3, "old_price": 15000},
        ],
    }


async def test_sixth_import_drops_oldest_history_row(shop_session):
    city = await _seed(shop_session)
    service = ImportHistoryService(shop_session)

    for index in range(6):
        await _importer(shop_session, city).apply(
            _sheet(_fly(5 + index), _jet(3)),
            applied_by=1001 + index,
        )
        assert await _history_count(shop_session) == min(index + 1, 5)

    rows = await service.list_recent(limit=10)
    assert [row.applied_by for row in rows] == [1006, 1005, 1004, 1003, 1002]
    assert [
        json.loads(row.snapshot_json)["updated_batches"][0]["old_qty"] for row in rows
    ] == [9, 8, 7, 6, 5]
    assert await shop_session.scalar(
        select(ImportHistory.id).where(ImportHistory.applied_by == 1001)
    ) is None


async def test_revert_restores_updated_and_zeroes_created_batches(shop_session):
    city = await _seed(shop_session)
    await _importer(shop_session, city).apply(SHEET, applied_by=7)
    warrior = await _batch(shop_session, "Alpha")
    history = await _only_history(shop_session)

    result = await ImportHistoryService(shop_session).revert_import(history.id)

    assert result == {"restored_batches": 3, "protected_reservations": 0}
    assert history.reverted_at is not None
    saved = await shop_session.get(ShopBatch, warrior.id)
    assert saved is not None
    assert saved.remaining_quantity == 0
    assert await _stock(shop_session) == [
        ("Клюшки", "sticks", "Bauer", "Flylite", 4, 4, 12990),
        ("Клюшки", "sticks", "CCM", "Jetspeed", 3, 3, 15000),
        ("Клюшки", "sticks", "Warrior", "Alpha", 0, 1, 8000),
        ("Шлемы", "gear", "Bauer", "Hyperlite", 2, 2, 14000),
    ]


@pytest.mark.parametrize(
    "status",
    [ReservationStatus.WAITING, "active"],
    ids=["waiting", "active"],
)
async def test_revert_keeps_live_reservation_on_created_batch(shop_session, status):
    city = await _seed(shop_session)
    await _importer(shop_session, city).apply(
        _sheet(_fly(4), _jet(3), _warrior(5)),
        applied_by=8,
    )
    warrior = await _batch(shop_session, "Alpha")
    reservation = await _reserve(shop_session, warrior, 2, status, 801)
    before = _reservation_snapshot(reservation)
    history = await _only_history(shop_session)

    result = await ImportHistoryService(shop_session).revert_import(history.id)

    assert result == {"restored_batches": 1, "protected_reservations": 1}
    saved = await shop_session.get(ShopBatch, warrior.id)
    assert saved is not None
    assert saved.remaining_quantity == 2
    kept = await shop_session.get(ShopReservation, reservation.id)
    assert kept is not None
    assert _reservation_snapshot(kept) == before
    assert await _stock(shop_session) == [
        ("Клюшки", "sticks", "Bauer", "Flylite", 4, 4, 12990),
        ("Клюшки", "sticks", "CCM", "Jetspeed", 3, 3, 15000),
        ("Клюшки", "sticks", "Warrior", "Alpha", 2, 5, 8000),
        ("Шлемы", "gear", "Bauer", "Hyperlite", 2, 2, 14000),
    ]


async def test_revert_does_not_drop_refilled_batch_below_waiting(shop_session):
    city = await _seed(shop_session)
    jet = await _batch(shop_session, "Jetspeed")
    jet.remaining_quantity = 0
    await shop_session.flush()
    await _importer(shop_session, city).apply(
        _sheet(_fly(4), _jet(5, 17000)),
        applied_by=9,
    )
    reservation = await _reserve(shop_session, jet, 2, ReservationStatus.WAITING, 901)
    before = _reservation_snapshot(reservation)
    history = await _only_history(shop_session)

    result = await ImportHistoryService(shop_session).revert_import(history.id)

    assert result == {"restored_batches": 1, "protected_reservations": 1}
    saved = await shop_session.get(ShopBatch, jet.id)
    assert saved is not None
    assert saved.remaining_quantity == 2
    assert int(Decimal(saved.sell_price)) == 15000
    kept = await shop_session.get(ShopReservation, reservation.id)
    assert kept is not None
    assert _reservation_snapshot(kept) == before


async def test_sold_and_cancelled_reservations_do_not_hold_remaining(shop_session):
    city = await _seed(shop_session)
    jet = await _batch(shop_session, "Jetspeed")
    jet.remaining_quantity = 0
    await shop_session.flush()
    await _importer(shop_session, city).apply(
        _sheet(_fly(4), _jet(5), _warrior(4)),
        applied_by=10,
    )
    warrior = await _batch(shop_session, "Alpha")
    sold = await _reserve(shop_session, warrior, 2, ReservationStatus.SOLD, 1001)
    cancelled = await _reserve(shop_session, jet, 2, ReservationStatus.CANCELLED, 1002)
    sold_before = _reservation_snapshot(sold)
    cancelled_before = _reservation_snapshot(cancelled)
    history = await _only_history(shop_session)

    result = await ImportHistoryService(shop_session).revert_import(history.id)

    assert result == {"restored_batches": 2, "protected_reservations": 0}
    saved_warrior = await shop_session.get(ShopBatch, warrior.id)
    saved_jet = await shop_session.get(ShopBatch, jet.id)
    assert saved_warrior is not None
    assert saved_jet is not None
    assert saved_warrior.remaining_quantity == 0
    assert saved_jet.remaining_quantity == 0
    kept_sold = await shop_session.get(ShopReservation, sold.id)
    kept_cancelled = await shop_session.get(ShopReservation, cancelled.id)
    assert kept_sold is not None
    assert kept_cancelled is not None
    assert _reservation_snapshot(kept_sold) == sold_before
    assert _reservation_snapshot(kept_cancelled) == cancelled_before


async def test_second_revert_raises_value_error(shop_session):
    city = await _seed(shop_session)
    await _importer(shop_session, city).apply(
        _sheet(_fly(2, 10000), _jet(3)),
        applied_by=11,
    )
    history = await _only_history(shop_session)
    service = ImportHistoryService(shop_session)

    await service.revert_import(history.id)

    assert history.reverted_at is not None
    assert await _stock(shop_session) == _SEED_STOCK
    stamp = history.reverted_at
    with pytest.raises(ValueError, match="Импорт уже отменён или не найден"):
        await service.revert_import(history.id)
    assert history.reverted_at == stamp
    assert await _stock(shop_session) == _SEED_STOCK
