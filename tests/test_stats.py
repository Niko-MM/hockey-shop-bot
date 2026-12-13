"""Сводка б/у: окно дней, сутки по Москве, колода и очередь."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from config import settings
from db.shop_models import (
    BotUser,
    ShopAdmin,
    UsedOrder,
    UsedOrderStatus,
    UsedPhoto,
    UsedStick,
    UsedStickStatus,
)
from repositories.stats import StatsRepository, UsedContributor

pytestmark = pytest.mark.asyncio

NOW = datetime(2026, 12, 13, 18, 0, tzinfo=timezone.utc)  # 21:00 МСК; сутки МСК начались в 2026-12-12 21:00 UTC.
TODAY_AT = datetime(2026, 12, 13, 10, 0, tzinfo=timezone.utc)
MAKSIM_AT = datetime(2026, 12, 12, 22, 0, tzinfo=timezone.utc)
BEFORE_TODAY = datetime(2026, 12, 12, 20, 59, tzinfo=timezone.utc)

# available с фото: две сегодня у Ивана, Максим, legacy, граница суток, автор «ID 4».
_IN_DECK = 6


@pytest.fixture(autouse=True)
def moscow_shop_tz(monkeypatch):
    monkeypatch.setattr(settings, "shop_tz", "Europe/Moscow")


def _stick(
    stick_id: int,
    created_at: datetime,
    created_by: int | None,
    status: UsedStickStatus,
) -> UsedStick:
    return UsedStick(
        id=stick_id,
        kind="player",
        grip="left",
        price=Decimal("2500"),
        description="Bauer",
        status=status,
        created_at=created_at,
        created_by=created_by,
    )


async def _seed(session) -> None:
    """Иван — админ, Максим — только пользователь бота, у 3 и 4 профиля нет.

    Граница 20:59 UTC без автора: она внутри окна 7 суток, но не должна попасть в «сегодня».
    Клюшка «ID 4» старше 30 суток, чтобы не раздвигать короткие окна.
    """
    session.add(ShopAdmin(id=1, telegram_id=1, name="Иван"))
    session.add(
        BotUser(
            telegram_id=2,
            full_name="Максим",
            first_seen_at=NOW,
            last_seen_at=NOW,
        )
    )
    sticks = [
        _stick(1, TODAY_AT, 1, UsedStickStatus.AVAILABLE),
        _stick(2, TODAY_AT, 1, UsedStickStatus.AVAILABLE),
        _stick(3, NOW - timedelta(days=5), 1, UsedStickStatus.AVAILABLE),
        _stick(4, NOW - timedelta(days=20), 1, UsedStickStatus.RESERVED),
        _stick(5, MAKSIM_AT, 2, UsedStickStatus.AVAILABLE),
        _stick(6, NOW - timedelta(days=60), 3, UsedStickStatus.SOLD),
        _stick(7, TODAY_AT, None, UsedStickStatus.AVAILABLE),
        _stick(8, BEFORE_TODAY, None, UsedStickStatus.AVAILABLE),
        _stick(9, NOW - timedelta(days=90), 4, UsedStickStatus.AVAILABLE),
    ]
    session.add_all(sticks)
    await session.flush()
    # id 3 — единственная available без фото. reserved и sold фото имеют, но в колоду не входят.
    session.add_all(
        [
            UsedPhoto(id=photo_id, stick_id=stick_id, file_id=f"shot-{stick_id}", position=0)
            for photo_id, stick_id in enumerate((1, 2, 4, 5, 6, 7, 8, 9), start=1)
        ]
    )
    session.add(
        UsedOrder(id=1, stick_id=4, status=UsedOrderStatus.WAITING)
    )
    await session.flush()


async def test_seven_day_contributors_are_ivan_and_maxim(shop_session):
    """За 7 суток Иван 3/2 и Максим 1/1. Клюшка 60 дней назад в это окно не входит."""
    await _seed(shop_session)

    summary = await StatsRepository(shop_session).summary(7, now=NOW)

    assert summary.used_contributors == (
        UsedContributor("Иван", 3, 2),
        UsedContributor("Максим", 1, 1),
    )


async def test_wider_window_adds_older_authors(shop_session):
    """За 30 суток у Ивана все четыре. За всё время появляются C и автор без профиля."""
    await _seed(shop_session)
    repo = StatsRepository(shop_session)

    month = await repo.summary(30, now=NOW)
    entire = await repo.summary(None, now=NOW)

    assert month.used_contributors == (
        UsedContributor("Иван", 4, 2),
        UsedContributor("Максим", 1, 1),
    )
    assert entire.used_contributors == (
        UsedContributor("Иван", 4, 2),
        UsedContributor("ID 3", 1, 0),
        UsedContributor("ID 4", 1, 0),
        UsedContributor("Максим", 1, 1),
    )


async def test_today_deck_and_waiting_ignore_the_window(shop_session):
    """Сегодня — 4 клюшки при любом окне. 20:59 UTC ещё вчера по Москве.

    Колода считает только available с фото. Ожидает одна заявка, и это не зависит от days.
    """
    await _seed(shop_session)
    repo = StatsRepository(shop_session)

    for days in (7, 30, None):
        summary = await repo.summary(days, now=NOW)

        assert summary.used_added_today == 4
        assert summary.used_in_deck == _IN_DECK
        assert summary.used_waiting == 1
