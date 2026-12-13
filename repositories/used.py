"""Запись б/у клюшки в колоду. Сессию не коммитит."""

from __future__ import annotations

from decimal import Decimal

from sqlalchemy.ext.asyncio import AsyncSession

from db.shop_models import UsedPhoto, UsedStick, UsedStickStatus
from services.order_code import allocate

_PHOTO_LIMIT = 10


class UsedStickRepository:
    """Создание б/у клюшки. Сессию не коммитит — это делает middleware."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def create(
        self,
        *,
        kind: str,
        grip: str,
        description: str,
        photos: list[str],
        created_by: int | None,
        price: Decimal | None,
    ) -> UsedStick:
        """Кладёт клюшку в колоду и до десяти фото по порядку списка.

        Пустой список фото — ошибка: клюшку без снимка не сохраняем.
        """
        if not photos:
            raise ValueError("Нужно хотя бы одно фото.")

        stick = UsedStick(
            id=await allocate(self._session, "used"),
            kind=kind,
            grip=grip,
            price=price or Decimal("0"),
            description=description,
            status=UsedStickStatus.AVAILABLE,
            created_by=created_by,
        )
        self._session.add(stick)
        await self._session.flush()
        for position, file_id in enumerate(photos[:_PHOTO_LIMIT]):
            self._session.add(
                UsedPhoto(stick_id=stick.id, file_id=file_id, position=position)
            )
        await self._session.flush()
        return stick
