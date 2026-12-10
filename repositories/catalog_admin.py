"""Категории и фото моделей для кабинета. Сессию не коммитит."""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import case, delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from db.shop_models import (
    AttributeValue,
    Brand,
    Category,
    CategoryAttribute,
    ProductModel,
    ReservationStatus,
    ShopBatch,
    ShopReservation,
    Variant,
    VariantValue,
)


class CategoryInUseError(Exception):
    """Партии категории есть в бронях. Удаление сломает внешние ключи истории."""

    def __init__(self, category_id: int, category_name: str) -> None:
        self.category_id = category_id
        self.category_name = category_name
        super().__init__(
            f"Категорию «{category_name}» нельзя удалить: на неё есть брони. Скрой её."
        )


@dataclass(frozen=True)
class CategoryView:
    """Строка списка категорий.

    free_count — штуки, которые ещё можно продать: остаток партий минус брони waiting.
    """

    id: int
    name: str
    section: str
    is_hidden: bool
    model_count: int
    free_count: int


@dataclass(frozen=True)
class ModelView:
    """Модель в списке кабинета."""

    id: int
    brand_name: str
    name: str
    has_photo: bool


class CatalogAdmin:
    """Скрытие, удаление категорий и снимки моделей. Сессию не коммитит."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def categories(self) -> list[CategoryView]:
        """Все категории в порядке кнопок, включая скрытые."""
        rows = (
            await self._session.scalars(select(Category).order_by(Category.position, Category.id))
        ).all()
        model_counts = await self._model_counts()
        free_counts = await self._free_counts()
        return [
            CategoryView(
                id=row.id,
                name=row.name,
                section=row.section,
                is_hidden=bool(row.is_hidden),
                model_count=model_counts.get(row.id, 0),
                free_count=free_counts.get(row.id, 0),
            )
            for row in rows
        ]

    async def set_hidden(self, category_id: int, hidden: bool) -> None:
        """Меняет is_hidden. Модели, партии и брони не трогает.

        Нет такой категории — ничего не делает.
        """
        category = await self._session.get(Category, category_id)
        if category is None:
            return
        category.is_hidden = hidden
        await self._session.flush()

    async def delete_category(self, category_id: int) -> None:
        """Удаляет категорию и каскадно модели, варианты, значения и партии.

        Бронь любого статуса держит партию: иначе внешний ключ истории не даст
        удалить. В этом случае ничего не стирает и бросает CategoryInUseError.
        Нет такой категории — ничего не делает.
        """
        category = await self._session.get(Category, category_id)
        if category is None:
            return
        if await self._has_reservations(category_id):
            raise CategoryInUseError(category.id, category.name)

        model_ids = await self._ids(
            select(ProductModel.id).where(ProductModel.category_id == category_id)
        )
        variant_ids: list[int] = []
        if model_ids:
            variant_ids = await self._ids(
                select(Variant.id).where(Variant.model_id.in_(model_ids))
            )
        attribute_ids = await self._ids(
            select(CategoryAttribute.id).where(CategoryAttribute.category_id == category_id)
        )

        if variant_ids:
            await self._session.execute(
                delete(ShopBatch).where(ShopBatch.variant_id.in_(variant_ids))
            )
            await self._session.execute(
                delete(VariantValue).where(VariantValue.variant_id.in_(variant_ids))
            )
            await self._session.execute(delete(Variant).where(Variant.id.in_(variant_ids)))
        if model_ids:
            await self._session.execute(
                delete(ProductModel).where(ProductModel.id.in_(model_ids))
            )
        if attribute_ids:
            await self._session.execute(
                delete(VariantValue).where(VariantValue.attribute_id.in_(attribute_ids))
            )
            await self._session.execute(
                delete(AttributeValue).where(AttributeValue.attribute_id.in_(attribute_ids))
            )
            await self._session.execute(
                delete(CategoryAttribute).where(CategoryAttribute.id.in_(attribute_ids))
            )
        await self._session.execute(delete(Category).where(Category.id == category_id))
        await self._session.flush()

    async def models(self, category_id: int) -> list[ModelView]:
        """Модели категории по имени фирмы и модели. has_photo — есть ли photo_file_id."""
        rows = (
            await self._session.execute(
                select(ProductModel, Brand.name)
                .join(Brand, Brand.id == ProductModel.brand_id)
                .where(ProductModel.category_id == category_id)
                .order_by(Brand.name, ProductModel.name, ProductModel.id)
            )
        ).all()
        return [
            ModelView(
                id=model.id,
                brand_name=brand_name,
                name=model.name,
                has_photo=bool(model.photo_file_id),
            )
            for model, brand_name in rows
        ]

    async def set_photo(self, model_id: int, file_id: str) -> None:
        """Пишет photo_file_id модели. Нет модели — ничего не делает."""
        model = await self._session.get(ProductModel, model_id)
        if model is None:
            return
        model.photo_file_id = file_id
        await self._session.flush()

    async def clear_photo(self, model_id: int) -> None:
        """Очищает photo_file_id модели. Нет модели — ничего не делает."""
        model = await self._session.get(ProductModel, model_id)
        if model is None:
            return
        model.photo_file_id = None
        await self._session.flush()

    async def _model_counts(self) -> dict[int, int]:
        rows = (
            await self._session.execute(
                select(ProductModel.category_id, func.count(ProductModel.id)).group_by(
                    ProductModel.category_id
                )
            )
        ).all()
        return {category_id: int(count) for category_id, count in rows}

    async def _free_counts(self) -> dict[int, int]:
        """Остаток минус штуки в бронях waiting. По партии ниже нуля не уходим."""
        held = (
            select(
                ShopReservation.batch_id.label("batch_id"),
                func.sum(ShopReservation.quantity).label("qty"),
            )
            .where(ShopReservation.status == ReservationStatus.WAITING)
            .group_by(ShopReservation.batch_id)
            .subquery()
        )
        available = ShopBatch.remaining_quantity - func.coalesce(held.c.qty, 0)
        free = case((available > 0, available), else_=0)
        rows = (
            await self._session.execute(
                select(ProductModel.category_id, func.coalesce(func.sum(free), 0))
                .select_from(ShopBatch)
                .join(Variant, Variant.id == ShopBatch.variant_id)
                .join(ProductModel, ProductModel.id == Variant.model_id)
                .outerjoin(held, held.c.batch_id == ShopBatch.id)
                .group_by(ProductModel.category_id)
            )
        ).all()
        return {category_id: int(count) for category_id, count in rows}

    async def _has_reservations(self, category_id: int) -> bool:
        """Любой статус: waiting, sold и cancelled одинаково держат партию."""
        reservation_id = await self._session.scalar(
            select(ShopReservation.id)
            .join(ShopBatch, ShopBatch.id == ShopReservation.batch_id)
            .join(Variant, Variant.id == ShopBatch.variant_id)
            .join(ProductModel, ProductModel.id == Variant.model_id)
            .where(ProductModel.category_id == category_id)
            .limit(1)
        )
        return reservation_id is not None

    async def _ids(self, statement) -> list[int]:
        return list(await self._session.scalars(statement))
