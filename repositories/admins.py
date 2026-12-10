"""Админы магазина: таблица admins. Владельцев из OWNER_IDS сюда не пишем."""

from __future__ import annotations

from collections.abc import Iterable

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from db.shop_models import ShopAdmin


class AdminRepository:
    """Чтение и запись admins. Сессию не коммитит — это делает middleware."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def list(self) -> list[ShopAdmin]:
        """Все админы в порядке добавления."""
        rows = await self._session.scalars(select(ShopAdmin).order_by(ShopAdmin.id))
        return list(rows.all())

    async def add(
        self,
        telegram_id: int,
        name: str,
        username: str | None,
        added_by: int | None,
    ) -> bool:
        """Добавляет админа. True — такой telegram_id уже был, строку не трогаем."""
        if await self.exists(telegram_id):
            return True
        self._session.add(
            ShopAdmin(
                telegram_id=telegram_id,
                name=name,
                username=username,
                added_by=added_by,
            )
        )
        await self._session.flush()
        return False

    async def remove(self, telegram_id: int) -> bool:
        """Удаляет админа. True — строка была. Чужого id в таблице нет — без ошибки."""
        admin = await self._session.scalar(
            select(ShopAdmin).where(ShopAdmin.telegram_id == telegram_id)
        )
        if admin is None:
            return False
        await self._session.delete(admin)
        await self._session.flush()
        return True

    async def exists(self, telegram_id: int) -> bool:
        """Есть ли этот telegram_id в таблице."""
        admin_id = await self._session.scalar(
            select(ShopAdmin.id).where(ShopAdmin.telegram_id == telegram_id)
        )
        return admin_id is not None

    async def ids(self) -> list[int]:
        """telegram_id всех админов в порядке добавления."""
        rows = await self._session.scalars(
            select(ShopAdmin.telegram_id).order_by(ShopAdmin.id)
        )
        return list(rows.all())

    async def bootstrap(self, ids: Iterable[int]) -> None:
        """Разовый перенос списка id, только если таблица ещё пустая."""
        occupied = await self._session.scalar(select(ShopAdmin.id).limit(1))
        if occupied is not None:
            return

        seen: set[int] = set()
        for telegram_id in ids:
            if telegram_id in seen:
                continue
            seen.add(telegram_id)
            # В переносе есть только номер: имени нет, пишем его в name.
            self._session.add(
                ShopAdmin(
                    telegram_id=telegram_id,
                    name=str(telegram_id),
                    username=None,
                    added_by=None,
                )
            )
        if seen:
            await self._session.flush()
