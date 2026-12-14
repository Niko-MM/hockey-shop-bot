"""Свободный остаток раздела: партии, которые ещё можно забронировать."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql import Select

from db.shop_models import (
    AttributeValue,
    Brand,
    Category,
    CategoryAttribute,
    ModelPhoto,
    ProductModel,
    ReservationStatus,
    ShopBatch,
    ShopReservation,
    Variant,
    VariantValue,
)


@dataclass(frozen=True)
class StockItem:
    """Одна партия на витрине.

    values — поле категории → (id значения, имя поля, значение).
    photo_file_ids — фото цвета партии, иначе общие фото модели, иначе пусто.
    photo_file_id — первое из них, иначе None.
    free — штуки, которые ещё не держат брони waiting. price — цена продажи в рублях.
    category_position — позиция категории на витрине (Category.position).
    """

    batch_id: int
    category_id: int
    category_name: str
    brand_id: int
    brand_name: str
    model_id: int
    model_name: str
    photo_file_id: str | None
    values: dict[int, tuple[int, str, str]]
    free: int
    price: int
    photo_file_ids: tuple[str, ...] = ()
    category_position: int = 0

    def __post_init__(self) -> None:
        """Один file_id в старом вызове становится альбомом из одного снимка."""
        if self.photo_file_ids:
            object.__setattr__(self, "photo_file_id", self.photo_file_ids[0])
            return
        if self.photo_file_id is not None:
            object.__setattr__(self, "photo_file_ids", (self.photo_file_id,))


class StockLoader:
    """Грузит свободные позиции одного раздела. Сессию не коммитит."""

    async def load(self, session: AsyncSession, section: str) -> list[StockItem]:
        """Партии раздела, которые покупатель ещё может взять.

        Первый запрос: остаток партии минус сумма броней waiting (подзапрос с GROUP BY).
        Второй: все фото моделей раздела из model_photos. Скрытая категория и free <= 0 не попадают.
        Нет значений полей — пустой values.
        """
        rows = (await session.execute(_stock_statement(section))).mappings().all()
        photos = await _model_photos(session, section)
        return _collect(rows, photos)


def _stock_statement(section: str) -> Select:
    """Партии раздела со значениями полей и числом штук в бронях waiting."""
    held = (
        select(
            ShopReservation.batch_id.label("batch_id"),
            func.sum(ShopReservation.quantity).label("held_qty"),
        )
        .where(ShopReservation.status == ReservationStatus.WAITING)
        .group_by(ShopReservation.batch_id)
        .subquery()
    )
    return (
        select(
            ShopBatch.id.label("batch_id"),
            ShopBatch.remaining_quantity.label("remaining"),
            ShopBatch.sell_price.label("price"),
            func.coalesce(held.c.held_qty, 0).label("held"),
            Category.id.label("category_id"),
            Category.name.label("category_name"),
            Category.position.label("category_position"),
            Brand.id.label("brand_id"),
            Brand.name.label("brand_name"),
            ProductModel.id.label("model_id"),
            ProductModel.name.label("model_name"),
            CategoryAttribute.id.label("attr_id"),
            CategoryAttribute.name.label("attr_name"),
            AttributeValue.id.label("value_id"),
            AttributeValue.value.label("attr_value"),
        )
        .select_from(ShopBatch)
        .join(Variant, Variant.id == ShopBatch.variant_id)
        .join(ProductModel, ProductModel.id == Variant.model_id)
        .join(Brand, Brand.id == ProductModel.brand_id)
        .join(Category, Category.id == ProductModel.category_id)
        .outerjoin(held, held.c.batch_id == ShopBatch.id)
        .outerjoin(VariantValue, VariantValue.variant_id == Variant.id)
        .outerjoin(CategoryAttribute, CategoryAttribute.id == VariantValue.attribute_id)
        .outerjoin(AttributeValue, AttributeValue.id == VariantValue.value_id)
        .where(
            Category.section == section,
            Category.is_hidden.is_(False),
        )
        .order_by(ShopBatch.id, CategoryAttribute.position, CategoryAttribute.id)
    )


async def _model_photos(
    session: AsyncSession, section: str
) -> dict[tuple[int, int | None], tuple[str, ...]]:
    """Все фото моделей раздела: (модель, цвет или None) → file_id по position, id."""
    rows = (
        await session.execute(
            select(ModelPhoto.model_id, ModelPhoto.value_id, ModelPhoto.file_id)
            .join(ProductModel, ProductModel.id == ModelPhoto.model_id)
            .join(Category, Category.id == ProductModel.category_id)
            .where(
                Category.section == section,
                Category.is_hidden.is_(False),
            )
            .order_by(ModelPhoto.position, ModelPhoto.id)
        )
    ).all()
    grouped: dict[tuple[int, int | None], list[str]] = {}
    for model_id, value_id, file_id in rows:
        grouped.setdefault((int(model_id), value_id), []).append(file_id)
    return {key: tuple(file_ids) for key, file_ids in grouped.items()}


def _batch_photos(
    draft: dict, photos: dict[tuple[int, int | None], tuple[str, ...]]
) -> tuple[str, ...]:
    """Фото цвета партии, если они есть, иначе общие фото модели."""
    model_id = draft["model_id"]
    for value_id, name, _raw in draft["values"].values():
        if name != "Цвет":
            continue
        color = photos.get((model_id, value_id))
        if color:
            return color
        break
    return photos.get((model_id, None), ())


def _collect(rows, photos: dict[tuple[int, int | None], tuple[str, ...]]) -> list[StockItem]:
    """Склеивает строки полей в одну позицию и выкидывает то, что уже не свободно."""
    drafts: dict[int, dict] = {}
    order: list[int] = []
    skipped: set[int] = set()
    for row in rows:
        batch_id = int(row["batch_id"])
        if batch_id in skipped:
            continue
        draft = drafts.get(batch_id)
        if draft is None:
            free = int(row["remaining"]) - int(row["held"])
            if free <= 0:
                skipped.add(batch_id)
                continue
            draft = {
                "batch_id": batch_id,
                "category_id": int(row["category_id"]),
                "category_name": row["category_name"],
                "category_position": int(row["category_position"]),
                "brand_id": int(row["brand_id"]),
                "brand_name": row["brand_name"],
                "model_id": int(row["model_id"]),
                "model_name": row["model_name"],
                "values": {},
                "free": free,
                "price": int(Decimal(row["price"])),
            }
            drafts[batch_id] = draft
            order.append(batch_id)
        if row["attr_id"] is None:
            continue
        draft["values"][int(row["attr_id"])] = (
            int(row["value_id"]),
            row["attr_name"],
            row["attr_value"],
        )
    items: list[StockItem] = []
    for batch_id in order:
        draft = drafts[batch_id]
        photo_file_ids = _batch_photos(draft, photos)
        items.append(
            StockItem(
                batch_id=draft["batch_id"],
                category_id=draft["category_id"],
                category_name=draft["category_name"],
                category_position=draft["category_position"],
                brand_id=draft["brand_id"],
                brand_name=draft["brand_name"],
                model_id=draft["model_id"],
                model_name=draft["model_name"],
                photo_file_id=photo_file_ids[0] if photo_file_ids else None,
                values=draft["values"],
                free=draft["free"],
                price=draft["price"],
                photo_file_ids=photo_file_ids,
            )
        )
    return items
