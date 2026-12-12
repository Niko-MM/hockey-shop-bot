"""История импорта прайса: снимок после apply и откат партий."""

import json
from decimal import Decimal

import pytest
from sqlalchemy import event, func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from db.shop_models import (
    Customer,
    ImportHistory,
    ReservationStatus,
    ShopBase,
    ShopBatch,
    ShopReservation,
    Variant,
    VariantValue,
)
from db.shop_seed import seed_shop_categories
from repositories.orders import OrdersRepository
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
        "version": 2,
        "mode": "sync",
        "created_batch_ids": [warrior.id],
        "updated_batches": [
            {
                "batch_id": fly_id,
                "old_qty": 4,
                "old_price": 12990,
                "new_qty": 2,
                "new_price": 9900,
            },
            {
                "batch_id": jet_id,
                "old_qty": 3,
                "old_price": 15000,
                "new_qty": 0,
                "new_price": 15000,
            },
        ],
        "added_batches": [],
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


async def test_revert_restores_updated_and_deletes_created_batches(shop_session):
    city = await _seed(shop_session)
    await _importer(shop_session, city).apply(SHEET, applied_by=7)
    warrior = await _batch(shop_session, "Alpha")
    warrior_id = warrior.id
    variant_id = warrior.variant_id
    history = await _only_history(shop_session)

    result = await ImportHistoryService(shop_session).revert_import(history.id)

    assert result == {
        "restored_batches": 2,
        "deleted_batches": 1,
        "protected_reservations": 0,
        "shortfall": 0,
    }
    assert history.reverted_at is not None
    assert await shop_session.get(ShopBatch, warrior_id) is None
    assert await shop_session.get(Variant, variant_id) is None
    values = await shop_session.scalar(
        select(func.count()).select_from(VariantValue).where(VariantValue.variant_id == variant_id)
    )
    assert int(values or 0) == 0
    assert await _stock(shop_session) == _SEED_STOCK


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

    assert result == {
        "restored_batches": 1,
        "deleted_batches": 0,
        "protected_reservations": 1,
        "shortfall": 0,
    }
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

    assert result == {
        "restored_batches": 1,
        "deleted_batches": 0,
        "protected_reservations": 1,
        "shortfall": 0,
    }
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

    assert result == {
        "restored_batches": 2,
        "deleted_batches": 0,
        "protected_reservations": 0,
        "shortfall": 0,
    }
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


async def test_apply_sale_revert_leaves_stock_after_delta(shop_session):
    """Лист 3→5, бронь закрыта sold на 2: откат снимает дельту и оставляет 1."""
    city = await _seed(shop_session)
    await _importer(shop_session, city).apply(
        _sheet(_fly(4), _jet(5)),
        applied_by=40,
    )
    jet = await _batch(shop_session, "Jetspeed")
    history = await _only_history(shop_session)
    assert json.loads(history.snapshot_json)["mode"] == "sync"
    assert json.loads(history.snapshot_json)["updated_batches"] == [
        {
            "batch_id": jet.id,
            "old_qty": 3,
            "old_price": 15000,
            "new_qty": 5,
            "new_price": 15000,
        }
    ]
    reservation = await _reserve(shop_session, jet, 2, ReservationStatus.WAITING, 4001)
    reservation.order_no = reservation.id
    await shop_session.flush()

    closed = await OrdersRepository(shop_session).close_reservation(
        reservation.id,
        sold=True,
        closed_by=40,
    )

    assert closed.already_closed is False
    await shop_session.refresh(jet)
    assert jet.remaining_quantity == 3
    sold = await shop_session.get(ShopReservation, reservation.id)
    assert sold is not None
    assert sold.status == ReservationStatus.SOLD

    result = await ImportHistoryService(shop_session).revert_import(history.id)

    assert result == {
        "restored_batches": 1,
        "deleted_batches": 0,
        "protected_reservations": 0,
        "shortfall": 0,
    }
    saved = await shop_session.get(ShopBatch, jet.id)
    assert saved is not None
    assert saved.remaining_quantity == 1
    assert int(Decimal(saved.sell_price)) == 15000
    assert await _stock(shop_session) == [
        ("Клюшки", "sticks", "Bauer", "Flylite", 4, 4, 12990),
        ("Клюшки", "sticks", "CCM", "Jetspeed", 1, 5, 15000),
        ("Шлемы", "gear", "Bauer", "Hyperlite", 2, 2, 14000),
    ]


async def test_revert_import_three_to_five_after_sale_of_two_leaves_one(shop_session):
    """Импорт 3→5, продажа 2: откат снимает дельту и оставляет 1, а не старые 3."""
    await _seed(shop_session)
    jet = await _batch(shop_session, "Jetspeed")
    jet.quantity_in = 5
    jet.remaining_quantity = 5
    await shop_session.flush()
    history = await ImportHistoryService(shop_session).record_import(
        applied_by=20,
        sheet_name="Клюшки",
        summary="3 → 5",
        created_batch_ids=[],
        updated_batches=[
            {
                "batch_id": jet.id,
                "old_qty": 3,
                "old_price": 15000,
                "new_qty": 5,
                "new_price": 15000,
            }
        ],
    )
    assert json.loads(history.snapshot_json)["updated_batches"] == [
        {
            "batch_id": jet.id,
            "old_qty": 3,
            "old_price": 15000,
            "new_qty": 5,
            "new_price": 15000,
        }
    ]
    await _reserve(shop_session, jet, 2, ReservationStatus.SOLD, 2001)
    jet.remaining_quantity = 3
    await shop_session.flush()

    result = await ImportHistoryService(shop_session).revert_import(history.id)

    assert result == {
        "restored_batches": 1,
        "deleted_batches": 0,
        "protected_reservations": 0,
        "shortfall": 0,
    }
    saved = await shop_session.get(ShopBatch, jet.id)
    assert saved is not None
    assert saved.remaining_quantity == 1
    assert int(Decimal(saved.sell_price)) == 15000


async def test_revert_keeps_created_batch_with_sold_at_held(shop_session):
    """Продажа не даёт удалить созданную партию, но остаток равен только held."""
    city = await _seed(shop_session)
    await _importer(shop_session, city).apply(
        _sheet(_fly(4), _jet(3), _warrior(5)),
        applied_by=21,
    )
    warrior = await _batch(shop_session, "Alpha")
    variant_id = warrior.variant_id
    await _reserve(shop_session, warrior, 2, ReservationStatus.SOLD, 2101)
    history = await _only_history(shop_session)

    result = await ImportHistoryService(shop_session).revert_import(history.id)

    assert result == {
        "restored_batches": 1,
        "deleted_batches": 0,
        "protected_reservations": 0,
        "shortfall": 0,
    }
    saved = await shop_session.get(ShopBatch, warrior.id)
    assert saved is not None
    assert saved.remaining_quantity == 0
    assert await shop_session.get(Variant, variant_id) is not None


async def test_revert_restores_price_only_while_it_matches_import(shop_session):
    await _seed(shop_session)
    fly = await _batch(shop_session, "Flylite")
    jet = await _batch(shop_session, "Jetspeed")
    fly.sell_price = Decimal(9900)
    jet.sell_price = Decimal(18000)
    await shop_session.flush()
    history = await ImportHistoryService(shop_session).record_import(
        applied_by=22,
        sheet_name="Клюшки",
        summary="цены",
        created_batch_ids=[],
        updated_batches=[
            {
                "batch_id": fly.id,
                "old_qty": 4,
                "old_price": 12990,
                "new_qty": 4,
                "new_price": 9900,
            },
            {
                "batch_id": jet.id,
                "old_qty": 3,
                "old_price": 15000,
                "new_qty": 3,
                "new_price": 17000,
            },
        ],
    )

    result = await ImportHistoryService(shop_session).revert_import(history.id)

    assert result["restored_batches"] == 2
    saved_fly = await shop_session.get(ShopBatch, fly.id)
    saved_jet = await shop_session.get(ShopBatch, jet.id)
    assert saved_fly is not None
    assert saved_jet is not None
    assert int(Decimal(saved_fly.sell_price)) == 12990
    assert int(Decimal(saved_jet.sell_price)) == 18000
    assert saved_fly.remaining_quantity == 4
    assert saved_jet.remaining_quantity == 3


async def test_v1_snapshot_restores_old_qty_and_price(shop_session):
    """Снимок без new_qty и new_price откатывает остаток и цену по-старому."""
    await _seed(shop_session)
    jet = await _batch(shop_session, "Jetspeed")
    jet.quantity_in = 9
    jet.remaining_quantity = 9
    jet.sell_price = Decimal(20000)
    await shop_session.flush()
    history = ImportHistory(
        applied_by=30,
        sheet_name="Клюшки",
        summary="v1",
        snapshot_json=json.dumps(
            {
                "created_batch_ids": [],
                "updated_batches": [
                    {"batch_id": jet.id, "old_qty": 3, "old_price": 15000},
                ],
            }
        ),
    )
    shop_session.add(history)
    await shop_session.flush()

    result = await ImportHistoryService(shop_session).revert_import(history.id)

    assert result == {
        "restored_batches": 1,
        "deleted_batches": 0,
        "protected_reservations": 0,
        "shortfall": 0,
    }
    saved = await shop_session.get(ShopBatch, jet.id)
    assert saved is not None
    assert saved.remaining_quantity == 3
    assert int(Decimal(saved.sell_price)) == 15000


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


async def test_committed_revert_blocks_second_session(tmp_path):
    """Две сессии одного файла: после commit второй откат не трогает остатки."""
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'shop.db'}")

    @event.listens_for(engine.sync_engine, "connect")
    def _enable_sqlite_fk(dbapi_connection, _connection_record) -> None:
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    maker = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    try:
        async with engine.begin() as connection:
            await connection.run_sync(ShopBase.metadata.create_all)

        async with maker() as session:
            await seed_shop_categories(session)
            city = await _seed(session)
            await _importer(session, city).apply(
                _sheet(_fly(2, 10000), _jet(3)),
                applied_by=12,
            )
            history_id = (await _only_history(session)).id
            await session.commit()

        async with maker() as first:
            assert await _stock(first) != _SEED_STOCK
            await ImportHistoryService(first).revert_import(history_id)
            await first.commit()
            assert await _stock(first) == _SEED_STOCK

        async with maker() as second:
            with pytest.raises(ValueError, match="Импорт уже отменён или не найден"):
                await ImportHistoryService(second).revert_import(history_id)
            assert await _stock(second) == _SEED_STOCK
    finally:
        await engine.dispose()


async def test_revert_supply_add_four_to_three_restores_three(shop_session):
    """Поступление +4 к партии с 3: откат возвращает остаток и приход к 3."""
    await _seed(shop_session)
    jet = await _batch(shop_session, "Jetspeed")
    jet.quantity_in += 4
    jet.remaining_quantity += 4
    await shop_session.flush()
    history = await ImportHistoryService(shop_session).record_supply(
        applied_by=50,
        sheet_name="Клюшки",
        summary="📥 +4 шт / новых партий 0",
        created_batch_ids=[],
        added_batches=[{"batch_id": jet.id, "qty": 4}],
    )
    assert json.loads(history.snapshot_json) == {
        "version": 2,
        "mode": "supply",
        "created_batch_ids": [],
        "updated_batches": [],
        "added_batches": [{"batch_id": jet.id, "qty": 4}],
    }

    result = await ImportHistoryService(shop_session).revert_import(history.id)

    assert result == {
        "restored_batches": 1,
        "deleted_batches": 0,
        "protected_reservations": 0,
        "shortfall": 0,
    }
    saved = await shop_session.get(ShopBatch, jet.id)
    assert saved is not None
    assert saved.remaining_quantity == 3
    assert saved.quantity_in == 3
    assert int(Decimal(saved.sell_price)) == 15000


async def test_revert_supply_waiting_six_leaves_six_and_shortfall_one(shop_session):
    """+4 к партии с 5, затем waiting на 6: снять можно 3 из 4, остаток 6, shortfall 1.

    До отката на складе 9. Формула: max(6, 9 − 4) = 6, недоснято 4 − (9 − 6) = 1.
    Приход не остаётся ниже нового остатка: max(9 − 4, 6, 1) = 6.
    """
    await _seed(shop_session)
    jet = await _batch(shop_session, "Jetspeed")
    jet.quantity_in = 5
    jet.remaining_quantity = 5
    await shop_session.flush()
    jet.quantity_in += 4
    jet.remaining_quantity += 4
    await shop_session.flush()
    history = await ImportHistoryService(shop_session).record_supply(
        applied_by=51,
        sheet_name="Клюшки",
        summary="📥 +4 шт / новых партий 0",
        created_batch_ids=[],
        added_batches=[{"batch_id": jet.id, "qty": 4}],
    )
    await _reserve(shop_session, jet, 6, ReservationStatus.WAITING, 5101)

    result = await ImportHistoryService(shop_session).revert_import(history.id)

    assert result == {
        "restored_batches": 1,
        "deleted_batches": 0,
        "protected_reservations": 1,
        "shortfall": 1,
    }
    saved = await shop_session.get(ShopBatch, jet.id)
    assert saved is not None
    assert saved.remaining_quantity == 6
    assert saved.quantity_in == 6


async def test_revert_supply_deletes_created_batch_without_reservations(shop_session):
    """Созданная поступлением партия без броней удаляется, соседняя остаётся."""
    await _seed(shop_session)
    fly = await _batch(shop_session, "Flylite")
    created = ShopBatch(
        variant_id=fly.variant_id,
        city_id=fly.city_id,
        sell_price=Decimal(8000),
        quantity_in=2,
        remaining_quantity=2,
    )
    shop_session.add(created)
    await shop_session.flush()
    created_id = created.id
    history = await ImportHistoryService(shop_session).record_supply(
        applied_by=52,
        sheet_name="Клюшки",
        summary="📥 +2 шт / новых партий 1",
        created_batch_ids=[created_id],
        added_batches=[],
    )

    result = await ImportHistoryService(shop_session).revert_import(history.id)

    assert result == {
        "restored_batches": 0,
        "deleted_batches": 1,
        "protected_reservations": 0,
        "shortfall": 0,
    }
    assert await shop_session.get(ShopBatch, created_id) is None
    assert await shop_session.get(Variant, fly.variant_id) is not None
    assert await _stock(shop_session) == _SEED_STOCK
