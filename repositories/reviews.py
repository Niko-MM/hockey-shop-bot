"""Отзывы покупателей. Сессию не коммитит."""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from db.shop_models import Review, ReviewPhoto

_PENDING = "pending"
_MODERATE_STATUSES = frozenset({"approved", "rejected"})


class ReviewRepository:
    """Чтение и модерация отзывов. Сессию не коммитит — это делает middleware."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def has_pending(self, user_id: int) -> bool:
        """Есть ли у покупателя отзыв со статусом pending."""
        review_id = await self._session.scalar(
            select(Review.id)
            .where(Review.user_id == user_id, Review.status == _PENDING)
            .limit(1)
        )
        return review_id is not None

    async def count_pending(self) -> int:
        """Сколько отзывов со статусом pending."""
        count = await self._session.scalar(
            select(func.count()).select_from(Review).where(Review.status == _PENDING)
        )
        return int(count or 0)

    async def list_pending(self, limit: int = 50) -> list[Review]:
        """Очередь модерации: pending от старых к новым, вместе с фото.

        Сначала меньший created_at, при равенстве — меньший id.
        """
        rows = await self._session.scalars(
            select(Review)
            .where(Review.status == _PENDING)
            .order_by(Review.created_at.asc(), Review.id.asc())
            .limit(limit)
            .options(selectinload(Review.photos))
        )
        return list(rows.all())

    async def create_review(
        self,
        user_id: int,
        author_name: str,
        rating: int,
        text: str,
        photo_file_ids: list[str],
    ) -> Review:
        """Создаёт отзыв pending и фото с position от 0. Возвращает отзыв с фото."""
        review = Review(
            user_id=user_id,
            author_name=author_name,
            rating=rating,
            text=text,
            status=_PENDING,
            photos=[
                ReviewPhoto(file_id=file_id, position=index)
                for index, file_id in enumerate(photo_file_ids)
            ],
        )
        self._session.add(review)
        await self._session.flush()
        stored = await self.get_by_id(review.id)
        return review if stored is None else stored

    async def count_approved(self) -> int:
        """Сколько отзывов со статусом approved."""
        count = await self._session.scalar(
            select(func.count()).select_from(Review).where(Review.status == "approved")
        )
        return int(count or 0)

    async def get_approved_by_offset(self, offset: int) -> Review | None:
        """Один approved: сначала поздний created_at, при равенстве — больший id."""
        return await self._session.scalar(
            select(Review)
            .where(Review.status == "approved")
            .order_by(Review.created_at.desc(), Review.id.desc())
            .offset(offset)
            .limit(1)
            .options(selectinload(Review.photos))
        )

    async def get_by_id(self, review_id: int) -> Review | None:
        """Отзыв по id вместе с фото. Нет строки — None."""
        return await self._session.scalar(
            select(Review).where(Review.id == review_id).options(selectinload(Review.photos))
        )

    async def moderate(self, review_id: int, status: str, moderator_id: int) -> Review | None:
        """Ставит approved или rejected одним UPDATE, пока отзыв ещё pending.

        Другой статус — ValueError. Нет строки или она уже не pending — None.
        Повторная модерация не переписывает первое решение.
        """
        if status not in _MODERATE_STATUSES:
            raise ValueError(f"Неизвестный статус отзыва: {status}")

        now = datetime.now(timezone.utc)
        res = await self._session.execute(
            update(Review)
            .where(Review.id == review_id, Review.status == _PENDING)
            .values(status=status, moderated_at=now, moderated_by=moderator_id)
            .execution_options(synchronize_session=False)
        )
        if res.rowcount != 1:
            return None
        # UPDATE не синхронизирует сессию: уже загруженный отзыв иначе останется pending.
        return await self._session.scalar(
            select(Review)
            .where(Review.id == review_id)
            .options(selectinload(Review.photos))
            .execution_options(populate_existing=True)
        )
