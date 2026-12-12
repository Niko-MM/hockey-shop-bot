"""Категории и фото моделей для кабинета. Сессию не коммитит."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy import and_, case, delete, distinct, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from db.shop_models import (
    AttributeValue,
    Brand,
    Category,
    CategoryAttribute,
    ModelColorPhoto,
    ModelPhoto,
    ProductModel,
    ReservationStatus,
    ShopBatch,
    ShopReservation,
    Variant,
    VariantValue,
)
from db.shop_seed import SYSTEM_CATEGORIES


class CategoryInUseError(Exception):
    """Есть брони waiting. Пока их не закроют, категорию не удаляем и не архивируем."""

    def __init__(self, category_id: int, category_name: str, waiting_count: int) -> None:
        self.category_id = category_id
        self.category_name = category_name
        self.waiting_count = waiting_count
        super().__init__(f"есть живые брони: {waiting_count} — закрой их")


# В одном альбоме Telegram не больше 10 фото (send_media_group).
_PHOTO_LIMIT = 10


def _photo_slot(value_id: int):
    """0 — общее фото модели (value_id IS NULL), иначе фото этого значения."""
    if value_id == 0:
        return ModelPhoto.value_id.is_(None)
    return ModelPhoto.value_id == value_id


@dataclass(frozen=True)
class CategoryView:
    """Строка списка категорий.

    free_count — штуки, которые ещё можно продать: остаток партий минус брони waiting.
    held_count — штуки в бронях waiting.
    """

    id: int
    name: str
    section: str
    is_hidden: bool
    is_system: bool
    model_count: int
    free_count: int
    held_count: int


@dataclass(frozen=True)
class CategoryCard:
    """Карточка категории: остатки и можно ли её удалить.

    can_delete — в waiting нет штук. delete_block пуст, когда can_delete.
    will_archive — есть брони: удаление спрячет категорию, а не сотрёт её.
    """

    id: int
    name: str
    section: str
    is_hidden: bool
    is_system: bool
    model_count: int
    models_with_photo: int
    variant_count: int
    free_count: int
    held_count: int
    reservation_count: int
    sold_count: int
    can_delete: bool
    delete_block: str | None
    will_archive: bool


@dataclass(frozen=True)
class ColorView:
    """Значение «Цвет» из вариантов модели и есть ли у него своё фото."""

    value_id: int
    value: str
    has_photo: bool


@dataclass(frozen=True)
class ModelView:
    """Модель в списке кабинета.

    colors_total — разные «Цвет» в вариантах. colors_with_photo — сколько из них с фото.
    """

    id: int
    brand_name: str
    name: str
    has_photo: bool
    colors_total: int
    colors_with_photo: int


class CatalogAdmin:
    """Скрытие, удаление и архив категорий, обнуление остатков и снимки моделей.

    Сессию не коммитит.
    """

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def categories(self) -> list[CategoryView]:
        """Категории не из архива, в порядке кнопок, включая скрытые."""
        rows = (
            await self._session.scalars(
                select(Category)
                .where(Category.archived_at.is_(None))
                .order_by(Category.position, Category.id)
            )
        ).all()
        model_counts = await self._model_counts()
        free_counts = await self._free_counts()
        held_counts = await self._held_counts()
        return [
            CategoryView(
                id=row.id,
                name=row.name,
                section=row.section,
                is_hidden=bool(row.is_hidden),
                is_system=row.name in SYSTEM_CATEGORIES,
                model_count=model_counts.get(row.id, 0),
                free_count=free_counts.get(row.id, 0),
                held_count=held_counts.get(row.id, 0),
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

    async def delete_category(self, category_id: int) -> str | None:
        """Удаляет категорию или убирает её в архив.

        Нет такой категории — None.
        Есть брони waiting — CategoryInUseError, ничего не меняет.
        Броней нет — стирает категорию и связанные строки, возвращает "deleted".
        Только sold и cancelled — остаток партий 0, категория скрыта и в архиве,
        возвращает "archived".
        """
        category = await self._session.get(Category, category_id)
        if category is None:
            return None
        waiting = await self._waiting_count(category_id)
        if waiting:
            raise CategoryInUseError(category.id, category.name, waiting)
        if await self._has_reservations(category_id):
            await self._archive_category(category)
            return "archived"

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
        value_ids: list[int] = []
        if attribute_ids:
            value_ids = await self._ids(
                select(AttributeValue.id).where(AttributeValue.attribute_id.in_(attribute_ids))
            )
        photo_match = []
        if model_ids:
            photo_match.append(ModelColorPhoto.model_id.in_(model_ids))
        if value_ids:
            photo_match.append(ModelColorPhoto.value_id.in_(value_ids))
        if photo_match:
            await self._session.execute(delete(ModelColorPhoto).where(or_(*photo_match)))
        album_match = []
        if model_ids:
            album_match.append(ModelPhoto.model_id.in_(model_ids))
        if value_ids:
            album_match.append(ModelPhoto.value_id.in_(value_ids))
        if album_match:
            await self._session.execute(delete(ModelPhoto).where(or_(*album_match)))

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
        return "deleted"

    async def _archive_category(self, category: Category) -> None:
        """Прячет категорию с закрытой историей: остаток её партий 0, метка архива."""
        await self._session.execute(
            update(ShopBatch)
            .where(
                ShopBatch.variant_id.in_(
                    select(Variant.id)
                    .join(ProductModel, ProductModel.id == Variant.model_id)
                    .where(ProductModel.category_id == category.id)
                )
            )
            .values(remaining_quantity=0)
        )
        category.is_hidden = True
        category.archived_at = datetime.now(timezone.utc)
        await self._session.flush()

    async def category_card(self, category_id: int) -> CategoryCard | None:
        """Сводка категории. Нет такой или она в архиве — None."""
        category = await self._session.get(Category, category_id)
        if category is None or category.archived_at is not None:
            return None
        is_system = category.name in SYSTEM_CATEGORIES
        model_count = await self._count(
            select(func.count())
            .select_from(ProductModel)
            .where(ProductModel.category_id == category_id)
        )
        models_with_photo = len(await self._general_photo_model_ids(category_id))
        variant_count = await self._count(
            select(func.count())
            .select_from(Variant)
            .join(ProductModel, ProductModel.id == Variant.model_id)
            .where(ProductModel.category_id == category_id)
        )
        reservation_count, sold_count = await self._reservation_totals(category_id)
        held_count = (await self._held_counts()).get(category_id, 0)
        waiting_count = await self._waiting_count(category_id)
        return CategoryCard(
            id=category.id,
            name=category.name,
            section=category.section,
            is_hidden=bool(category.is_hidden),
            is_system=is_system,
            model_count=model_count,
            models_with_photo=models_with_photo,
            variant_count=variant_count,
            free_count=(await self._free_counts()).get(category_id, 0),
            held_count=held_count,
            reservation_count=reservation_count,
            sold_count=sold_count,
            can_delete=held_count == 0,
            delete_block=None if held_count == 0 else f"есть живые брони: {waiting_count}",
            will_archive=reservation_count > 0,
        )

    async def reset_stock(self, category_id: int) -> int:
        """Обнуляет свободный остаток партий категории.

        remaining_quantity становится min(остаток, сумма waiting-броней партии).
        sold и cancelled не держат штуки. Возвращает, сколько свободных сняли
        (сумма free до обновления, как в _free_counts). Нет категории — 0.
        Сессию не коммитит.
        """
        freed = (await self._free_counts()).get(category_id, 0)
        held = (
            select(func.sum(ShopReservation.quantity))
            .where(
                ShopReservation.batch_id == ShopBatch.id,
                ShopReservation.status == ReservationStatus.WAITING,
            )
            .correlate(ShopBatch)
            .scalar_subquery()
        )
        await self._session.execute(
            update(ShopBatch)
            .where(
                ShopBatch.variant_id.in_(
                    select(Variant.id)
                    .join(ProductModel, ProductModel.id == Variant.model_id)
                    .where(ProductModel.category_id == category_id)
                )
            )
            .values(
                remaining_quantity=func.min(
                    ShopBatch.remaining_quantity,
                    func.coalesce(held, 0),
                )
            )
        )
        await self._session.flush()
        return freed

    async def models(self, category_id: int) -> list[ModelView]:
        """Модели категории по имени фирмы и модели. has_photo — есть общее фото."""
        rows = (
            await self._session.execute(
                select(ProductModel, Brand.name)
                .join(Brand, Brand.id == ProductModel.brand_id)
                .where(ProductModel.category_id == category_id)
                .order_by(Brand.name, ProductModel.name, ProductModel.id)
            )
        ).all()
        color_counts = await self._color_counts(category_id)
        photographed = await self._general_photo_model_ids(category_id)
        views: list[ModelView] = []
        for model, brand_name in rows:
            total, with_photo = color_counts.get(model.id, (0, 0))
            views.append(
                ModelView(
                    id=model.id,
                    brand_name=brand_name,
                    name=model.name,
                    has_photo=model.id in photographed,
                    colors_total=total,
                    colors_with_photo=with_photo,
                )
            )
        return views

    async def photos(self, model_id: int, value_id: int = 0) -> list[str]:
        """file_id слота по position, id. value_id 0 — общие фото (value_id IS NULL)."""
        rows = await self._session.scalars(
            select(ModelPhoto.file_id)
            .where(ModelPhoto.model_id == model_id, _photo_slot(value_id))
            .order_by(ModelPhoto.position, ModelPhoto.id)
        )
        return list(rows.all())

    async def add_photo(self, model_id: int, value_id: int, file_id: str) -> int:
        """Добавляет снимок в конец слота. В слоте не больше 10, иначе файл не пишется.

        Возвращает, сколько фото в слоте стало. Первый снимок пишет в старые колонки.
        """
        count = await self._count(
            select(func.count())
            .select_from(ModelPhoto)
            .where(ModelPhoto.model_id == model_id, _photo_slot(value_id))
        )
        if count >= _PHOTO_LIMIT:
            return count
        max_position = await self._session.scalar(
            select(func.max(ModelPhoto.position)).where(
                ModelPhoto.model_id == model_id,
                _photo_slot(value_id),
            )
        )
        self._session.add(
            ModelPhoto(
                model_id=model_id,
                value_id=None if value_id == 0 else value_id,
                file_id=file_id,
                position=0 if max_position is None else int(max_position) + 1,
            )
        )
        await self._session.flush()
        await self._mirror_first(model_id, value_id)
        await self._session.flush()
        return count + 1

    async def clear_photos(self, model_id: int, value_id: int = 0) -> None:
        """Снимает фото слота и очищает зеркало первого снимка."""
        await self._session.execute(
            delete(ModelPhoto).where(
                ModelPhoto.model_id == model_id,
                _photo_slot(value_id),
            )
        )
        await self._mirror_first(model_id, value_id)
        await self._session.flush()

    async def set_photo(self, model_id: int, file_id: str) -> None:
        """Заменяет общие фото модели одним снимком. Нет модели — ничего не делает."""
        if await self._session.get(ProductModel, model_id) is None:
            return
        await self.clear_photos(model_id)
        await self.add_photo(model_id, 0, file_id)

    async def clear_photo(self, model_id: int) -> None:
        """Снимает общие фото модели. Нет модели — ничего не делает."""
        if await self._session.get(ProductModel, model_id) is None:
            return
        await self.clear_photos(model_id)

    async def colors(self, model_id: int) -> list[ColorView]:
        """Значения «Цвет» из вариантов модели. Один цвет на нескольких вариантах — одна строка."""
        has_photo = func.max(case((ModelPhoto.id.is_not(None), 1), else_=0))
        rows = (
            await self._session.execute(
                select(AttributeValue.id, AttributeValue.value, has_photo)
                .select_from(Variant)
                .join(VariantValue, VariantValue.variant_id == Variant.id)
                .join(CategoryAttribute, CategoryAttribute.id == VariantValue.attribute_id)
                .join(AttributeValue, AttributeValue.id == VariantValue.value_id)
                .outerjoin(
                    ModelPhoto,
                    and_(
                        ModelPhoto.model_id == Variant.model_id,
                        ModelPhoto.value_id == AttributeValue.id,
                    ),
                )
                .where(
                    Variant.model_id == model_id,
                    CategoryAttribute.name == "Цвет",
                )
                .group_by(AttributeValue.id, AttributeValue.value)
                .order_by(AttributeValue.value, AttributeValue.id)
            )
        ).all()
        return [
            ColorView(value_id=value_id, value=value, has_photo=bool(flagged))
            for value_id, value, flagged in rows
        ]

    async def set_color_photo(self, model_id: int, value_id: int, file_id: str) -> None:
        """Заменяет фото цвета одним снимком. Повтор не копит строки зеркала."""
        await self.clear_photos(model_id, value_id)
        await self.add_photo(model_id, value_id, file_id)

    async def clear_color_photo(self, model_id: int, value_id: int) -> None:
        """Снимает фото цвета. Пустой слот не трогает остальные."""
        await self.clear_photos(model_id, value_id)

    async def _model_counts(self) -> dict[int, int]:
        rows = (
            await self._session.execute(
                select(ProductModel.category_id, func.count(ProductModel.id)).group_by(
                    ProductModel.category_id
                )
            )
        ).all()
        return {category_id: int(count) for category_id, count in rows}

    async def _held_counts(self) -> dict[int, int]:
        """Штуки в бронях waiting."""
        rows = (
            await self._session.execute(
                select(
                    ProductModel.category_id,
                    func.coalesce(func.sum(ShopReservation.quantity), 0),
                )
                .select_from(ShopReservation)
                .join(ShopBatch, ShopBatch.id == ShopReservation.batch_id)
                .join(Variant, Variant.id == ShopBatch.variant_id)
                .join(ProductModel, ProductModel.id == Variant.model_id)
                .where(ShopReservation.status == ReservationStatus.WAITING)
                .group_by(ProductModel.category_id)
            )
        ).all()
        return {category_id: int(count) for category_id, count in rows}

    async def _reservation_totals(self, category_id: int) -> tuple[int, int]:
        """Число броней категории и сколько из них продано."""
        sold = case((ShopReservation.status == ReservationStatus.SOLD, 1), else_=0)
        total, sold_count = (
            await self._session.execute(
                select(func.count(ShopReservation.id), func.coalesce(func.sum(sold), 0))
                .select_from(ShopReservation)
                .join(ShopBatch, ShopBatch.id == ShopReservation.batch_id)
                .join(Variant, Variant.id == ShopBatch.variant_id)
                .join(ProductModel, ProductModel.id == Variant.model_id)
                .where(ProductModel.category_id == category_id)
            )
        ).one()
        return int(total), int(sold_count)

    async def _count(self, statement) -> int:
        return int(await self._session.scalar(statement) or 0)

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

    async def _waiting_count(self, category_id: int) -> int:
        """Число броней waiting. Штуки внутри брони не складываем."""
        return await self._count(
            select(func.count())
            .select_from(ShopReservation)
            .join(ShopBatch, ShopBatch.id == ShopReservation.batch_id)
            .join(Variant, Variant.id == ShopBatch.variant_id)
            .join(ProductModel, ProductModel.id == Variant.model_id)
            .where(
                ProductModel.category_id == category_id,
                ShopReservation.status == ReservationStatus.WAITING,
            )
        )

    async def _has_reservations(self, category_id: int) -> bool:
        """Есть бронь любого статуса: waiting, sold или cancelled."""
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

    async def _general_photo_model_ids(self, category_id: int) -> set[int]:
        """Модели категории, у которых есть общее фото (value_id IS NULL)."""
        rows = await self._session.scalars(
            select(ModelPhoto.model_id)
            .join(ProductModel, ProductModel.id == ModelPhoto.model_id)
            .where(
                ProductModel.category_id == category_id,
                ModelPhoto.value_id.is_(None),
            )
            .distinct()
        )
        return set(rows.all())

    async def _mirror_first(self, model_id: int, value_id: int) -> None:
        """Первый снимок слота пишет в photo_file_id или model_color_photos. Пусто — очищает."""
        first = await self._session.scalar(
            select(ModelPhoto.file_id)
            .where(ModelPhoto.model_id == model_id, _photo_slot(value_id))
            .order_by(ModelPhoto.position, ModelPhoto.id)
            .limit(1)
        )
        if value_id == 0:
            model = await self._session.get(ProductModel, model_id)
            if model is None:
                return
            model.photo_file_id = first
            return
        current = await self._session.scalar(
            select(ModelColorPhoto).where(
                ModelColorPhoto.model_id == model_id,
                ModelColorPhoto.value_id == value_id,
            )
        )
        if first is None:
            if current is not None:
                await self._session.delete(current)
            return
        if current is None:
            self._session.add(
                ModelColorPhoto(model_id=model_id, value_id=value_id, file_id=first)
            )
            return
        current.file_id = first

    async def _color_counts(self, category_id: int) -> dict[int, tuple[int, int]]:
        """model_id → (сколько разных «Цвет» в вариантах, сколько из них с фото)."""
        with_photo = case((ModelPhoto.id.is_not(None), AttributeValue.id), else_=None)
        rows = (
            await self._session.execute(
                select(
                    Variant.model_id,
                    func.count(distinct(AttributeValue.id)),
                    func.count(distinct(with_photo)),
                )
                .select_from(Variant)
                .join(ProductModel, ProductModel.id == Variant.model_id)
                .join(VariantValue, VariantValue.variant_id == Variant.id)
                .join(CategoryAttribute, CategoryAttribute.id == VariantValue.attribute_id)
                .join(AttributeValue, AttributeValue.id == VariantValue.value_id)
                .outerjoin(
                    ModelPhoto,
                    and_(
                        ModelPhoto.model_id == Variant.model_id,
                        ModelPhoto.value_id == AttributeValue.id,
                    ),
                )
                .where(
                    ProductModel.category_id == category_id,
                    CategoryAttribute.name == "Цвет",
                )
                .group_by(Variant.model_id)
            )
        ).all()
        return {
            model_id: (int(total), int(photographed))
            for model_id, total, photographed in rows
        }
