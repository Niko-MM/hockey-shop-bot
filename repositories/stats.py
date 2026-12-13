"""Пользователи бота и сводка для кабинета. Сессию не коммитит."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import case, distinct, exists, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from config import settings
from db.shop_models import (
    BotUser,
    ReservationStatus,
    ShopAdmin,
    ShopReservation,
    UsedOrder,
    UsedOrderStatus,
    UsedPhoto,
    UsedStick,
    UsedStickStatus,
)

_NAME_LIMIT = 255
_USERNAME_LIMIT = 128


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _clip(value: str | None, limit: int) -> str | None:
    if value is None:
        return None
    text = value.strip()
    if not text:
        return None
    return text[:limit]


def _username(value: str | None) -> str | None:
    if value is None:
        return None
    return value.strip().lstrip("@")


def _since(days: int | None, now: datetime) -> datetime | None:
    """Начало окна: now минус days. days is None — за всё время."""
    if days is None:
        return None
    return _as_utc(now) - timedelta(days=days)


def _today_start(now: datetime) -> datetime:
    """Полночь текущих суток в settings.tz, переведённая в UTC.

    SQLite хранит created_at как наивный UTC — сравнивать только с UTC.
    """
    local = _as_utc(now).astimezone(settings.tz)
    midnight = local.replace(hour=0, minute=0, second=0, microsecond=0)
    return midnight.astimezone(timezone.utc)


def _contributor_name(
    telegram_id: int,
    admin_name: str | None,
    admin_username: str | None,
    full_name: str | None,
    username: str | None,
) -> str:
    """ShopAdmin.name, иначе имя из бота, иначе @ник, иначе ID."""
    if admin_name is not None and admin_name != str(telegram_id):
        return admin_name
    if full_name and full_name.strip():
        return full_name
    handle = _username(admin_username) or _username(username)
    if handle:
        return f"@{handle}"
    return f"ID {telegram_id}"


def _minutes_between(created: datetime, closed: datetime) -> float:
    delta = (_as_utc(closed) - _as_utc(created)).total_seconds() / 60
    return max(0.0, delta)


async def touch_user(session: AsyncSession, user: Any) -> None:
    """Запоминает, кто открыл бота.

    Новый telegram_id получает first_seen_at и last_seen_at.
    Повторный визит обновляет имя, ник и last_seen_at, первый визит не трогает.
    Пустое имя при повторе оставляет прежнее. Сессию не коммитит.
    """
    if user is None or getattr(user, "id", None) is None:
        return
    now = _utc_now()
    full_name = _clip(getattr(user, "full_name", None), _NAME_LIMIT)
    username = _clip(_username(getattr(user, "username", None)), _USERNAME_LIMIT)
    row = await session.get(BotUser, user.id)
    if row is None:
        session.add(
            BotUser(
                telegram_id=user.id,
                full_name=full_name,
                username=username,
                first_seen_at=now,
                last_seen_at=now,
            )
        )
    else:
        if full_name is not None:
            row.full_name = full_name
        row.username = username
        row.last_seen_at = now
    await session.flush()


@dataclass(frozen=True)
class UsedContributor:
    """Кто пополнял б/у: сколько за окно и сколько за сегодня."""

    name: str
    period: int
    today: int


@dataclass(frozen=True)
class StatsSummary:
    """Срез пользователей и заявок.

    total_users и waiting_orders — на сейчас.
    Новые, активные, покупатели и поступившие заявки — по окну since.
    Продажи, отмены и среднее время — по закрытию в том же окне.
    «Сейчас» — used_in_deck и used_waiting. «Сегодня» — по settings.tz.
    used_contributors — по окну и за сегодня.
    """

    total_users: int
    new_users: int
    active_users: int
    ordered_users: int
    repeat_users: int
    catalog_orders: int
    used_orders: int
    total_orders: int
    sold_orders: int
    cancelled_orders: int
    waiting_orders: int
    avg_process_minutes: float | None
    used_in_deck: int = 0
    used_waiting: int = 0
    used_added_today: int = 0
    used_contributors: tuple[UsedContributor, ...] = ()


class StatsRepository:
    """Сводка кабинета. Сессию не коммитит."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def summary(
        self, days: int | None, *, now: datetime | None = None
    ) -> StatsSummary:
        """Метрики за последние days суток. days is None — за всё время.

        now — точка «сейчас», по умолчанию текущее время. since считается от неё.
        Заявки и покупатели — по created_at, закрытые — по closed_at.
        Очередь waiting и всего пользователей — без окна.
        «Сегодня» для б/у — полночь в settings.tz.
        """
        now = now or _utc_now()
        since = _since(days, now)
        today = _today_start(now)
        ordered_users, repeat_users = await self._buyers(since)
        catalog_orders = await self._catalog_orders(since)
        used_orders = await self._used_orders(since)
        sold_orders = await self._closed_orders(since, sold=True)
        cancelled_orders = await self._closed_orders(since, sold=False)
        return StatsSummary(
            total_users=await self._count(BotUser),
            new_users=await self._count(BotUser, *_from(BotUser.first_seen_at, since)),
            active_users=await self._count(
                BotUser, *_from(BotUser.last_seen_at, since)
            ),
            ordered_users=ordered_users,
            repeat_users=repeat_users,
            catalog_orders=catalog_orders,
            used_orders=used_orders,
            total_orders=catalog_orders + used_orders,
            sold_orders=sold_orders,
            cancelled_orders=cancelled_orders,
            waiting_orders=await self._waiting_orders(),
            avg_process_minutes=await self._avg_process_minutes(since),
            used_in_deck=await self._used_in_deck(),
            used_waiting=await self._used_waiting(),
            used_added_today=await self._count(
                UsedStick, UsedStick.created_at >= today
            ),
            used_contributors=await self._used_contributors(since, today),
        )

    async def _buyers(self, since: datetime | None) -> tuple[int, int]:
        """Уникальные покупатели и те, у кого 2+ заявок. Строки одной заявки — один заказ."""
        shop_filters = [ShopReservation.order_no.is_not(None)]
        shop_filters.extend(_from(ShopReservation.created_at, since))
        shop_rows = (
            await self._session.execute(
                select(ShopReservation.customer_id, ShopReservation.order_no)
                .where(*shop_filters)
                .distinct()
            )
        ).all()
        used_filters = [UsedOrder.customer_id.is_not(None)]
        used_filters.extend(_from(UsedOrder.created_at, since))
        used_rows = (
            await self._session.execute(
                select(UsedOrder.customer_id).where(*used_filters)
            )
        ).all()
        counts: Counter[int] = Counter()
        for customer_id, _order_no in shop_rows:
            counts[customer_id] += 1
        for (customer_id,) in used_rows:
            counts[customer_id] += 1
        ordered = len(counts)
        repeat = sum(1 for total in counts.values() if total >= 2)
        return ordered, repeat

    async def _catalog_orders(self, since: datetime | None) -> int:
        filters = [ShopReservation.order_no.is_not(None)]
        filters.extend(_from(ShopReservation.created_at, since))
        return await self._count_distinct(ShopReservation.order_no, *filters)

    async def _used_orders(self, since: datetime | None) -> int:
        return await self._count(UsedOrder, *_from(UsedOrder.created_at, since))

    async def _closed_orders(self, since: datetime | None, *, sold: bool) -> int:
        """Уникальные order_no каталога плюс строки б/у. Окно — по closed_at."""
        shop_status = ReservationStatus.SOLD if sold else ReservationStatus.CANCELLED
        used_status = UsedOrderStatus.SOLD if sold else UsedOrderStatus.CANCELLED
        shop_filters = [
            ShopReservation.status == shop_status,
            ShopReservation.order_no.is_not(None),
            ShopReservation.closed_at.is_not(None),
        ]
        shop_filters.extend(_from(ShopReservation.closed_at, since))
        used_filters = [
            UsedOrder.status == used_status,
            UsedOrder.closed_at.is_not(None),
        ]
        used_filters.extend(_from(UsedOrder.closed_at, since))
        catalog = await self._count_distinct(ShopReservation.order_no, *shop_filters)
        used = await self._count(UsedOrder, *used_filters)
        return catalog + used

    async def _waiting_orders(self) -> int:
        """Сколько заявок ждут прямо сейчас, без окна."""
        catalog = await self._count_distinct(
            ShopReservation.order_no,
            ShopReservation.status == ReservationStatus.WAITING,
            ShopReservation.order_no.is_not(None),
        )
        used = await self._count(UsedOrder, UsedOrder.status == UsedOrderStatus.WAITING)
        return catalog + used

    async def _avg_process_minutes(self, since: datetime | None) -> float | None:
        """Средние минуты closed_at − created_at. Одна заявка каталога — один замер."""
        shop_filters = [
            ShopReservation.order_no.is_not(None),
            ShopReservation.closed_at.is_not(None),
        ]
        shop_filters.extend(_from(ShopReservation.closed_at, since))
        shop_rows = (
            await self._session.execute(
                select(
                    ShopReservation.order_no,
                    ShopReservation.created_at,
                    ShopReservation.closed_at,
                ).where(*shop_filters)
            )
        ).all()
        spans: dict[int, tuple[datetime, datetime]] = {}
        for order_no, created, closed in shop_rows:
            if closed is None:
                continue
            current = spans.get(order_no)
            if current is None:
                spans[order_no] = (created, closed)
                continue
            start = created if _as_utc(created) < _as_utc(current[0]) else current[0]
            end = closed if _as_utc(closed) > _as_utc(current[1]) else current[1]
            spans[order_no] = (start, end)

        used_filters = [UsedOrder.closed_at.is_not(None)]
        used_filters.extend(_from(UsedOrder.closed_at, since))
        used_rows = (
            await self._session.execute(
                select(UsedOrder.created_at, UsedOrder.closed_at).where(*used_filters)
            )
        ).all()

        samples = [
            _minutes_between(created, closed) for created, closed in spans.values()
        ]
        samples.extend(
            _minutes_between(created, closed)
            for created, closed in used_rows
            if closed is not None
        )
        if not samples:
            return None
        return sum(samples) / len(samples)

    async def _used_in_deck(self) -> int:
        """Клюшки available с фото: так их показывает колода."""
        has_photo = exists(
            select(UsedPhoto.id).where(UsedPhoto.stick_id == UsedStick.id)
        )
        return await self._count(
            UsedStick,
            UsedStick.status == UsedStickStatus.AVAILABLE,
            has_photo,
        )

    async def _used_waiting(self) -> int:
        """Сколько разных клюшек сейчас в заявке со статусом waiting."""
        return await self._count_distinct(
            UsedOrder.stick_id,
            UsedOrder.status == UsedOrderStatus.WAITING,
        )

    async def _used_contributors(
        self, since: datetime | None, today: datetime
    ) -> tuple[UsedContributor, ...]:
        """Кто добавлял б/у за окно. Сегодня — с полуночи, без автора строки нет."""
        period = (
            func.count(UsedStick.id)
            if since is None
            else func.sum(case((UsedStick.created_at >= since, 1), else_=0))
        )
        added_today = func.sum(case((UsedStick.created_at >= today, 1), else_=0))
        rows = (
            await self._session.execute(
                select(
                    UsedStick.created_by,
                    period,
                    added_today,
                    ShopAdmin.name,
                    ShopAdmin.username,
                    BotUser.full_name,
                    BotUser.username,
                )
                .outerjoin(ShopAdmin, ShopAdmin.telegram_id == UsedStick.created_by)
                .outerjoin(BotUser, BotUser.telegram_id == UsedStick.created_by)
                .where(UsedStick.created_by.is_not(None))
                .group_by(
                    UsedStick.created_by,
                    ShopAdmin.name,
                    ShopAdmin.username,
                    BotUser.full_name,
                    BotUser.username,
                )
                .having(period > 0)
            )
        ).all()
        contributors = [
            UsedContributor(
                name=_contributor_name(
                    int(telegram_id),
                    admin_name,
                    admin_username,
                    full_name,
                    username,
                ),
                period=int(period_count or 0),
                today=int(today_count or 0),
            )
            for (
                telegram_id,
                period_count,
                today_count,
                admin_name,
                admin_username,
                full_name,
                username,
            ) in rows
        ]
        contributors.sort(key=lambda item: (-item.period, item.name))
        return tuple(contributors)

    async def _count(self, model: Any, *filters: Any) -> int:
        statement = select(func.count()).select_from(model)
        if filters:
            statement = statement.where(*filters)
        return int(await self._session.scalar(statement) or 0)

    async def _count_distinct(self, column: Any, *filters: Any) -> int:
        statement = select(func.count(distinct(column)))
        if filters:
            statement = statement.where(*filters)
        return int(await self._session.scalar(statement) or 0)


def _from(column: Any, since: datetime | None) -> list[Any]:
    if since is None:
        return []
    return [column >= since]


def format_stats(summary: StatsSummary, period_label: str) -> str:
    """Текст отчёта: пользователи, воронка и ремонтные клюшки.

    Доли: оформившие от активных, повторные от оформивших,
    продано и отменено от заявок окна. Время — минуты, от часа ещё и часы.
    «Кто пополнял» — только если за окно кто-то добавлял б/у.
    Имена как есть: у отчёта нет parse_mode.
    """
    lines = [
        f"📊 Статистика · {period_label}",
        "",
        "👥 Пользователи",
        f"Всего: {summary.total_users}",
        f"Оформили заявку: {_with_share(summary.ordered_users, summary.active_users)}",
        f"Повторные: {_with_share(summary.repeat_users, summary.ordered_users)}",
        "",
        "🔄 Воронка заявок",
        (
            f"Всего: {summary.total_orders} "
            f"(Каталог: {summary.catalog_orders} · Б/у: {summary.used_orders})"
        ),
        f"Продано: {_with_share(summary.sold_orders, summary.total_orders)}",
        f"Отменено: {_with_share(summary.cancelled_orders, summary.total_orders)}",
        f"Ожидают: {summary.waiting_orders}",
        _process_line(summary.avg_process_minutes),
        "",
        "🏒 Ремонтные клюшки",
        f"В карусели сейчас: {summary.used_in_deck} шт.",
        f"В заявках (ожидают): {summary.used_waiting} шт.",
        f"Добавлено за сегодня: {summary.used_added_today} шт.",
    ]
    if summary.used_contributors:
        lines.append("Кто пополнял:")
        lines.extend(
            f"• {person.name}: {person.period} шт. (сегодня: {person.today})"
            for person in summary.used_contributors
        )
    return "\n".join(lines)


def _with_share(part: int, whole: int) -> str:
    if whole <= 0:
        return str(part)
    return f"{part} ({round(part * 100 / whole)}%)"


def _process_line(minutes: float | None) -> str:
    if minutes is None:
        return "⏱ Среднее время обработки заявки: —"
    total = max(0, int(round(minutes)))
    if total < 60:
        return f"⏱ Среднее время обработки заявки: {total} мин"
    hours, mins = divmod(total, 60)
    return f"⏱ Среднее время обработки заявки: {hours} ч {mins} мин"
