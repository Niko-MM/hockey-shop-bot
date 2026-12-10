"""Импорт листа: превью в savepoint и запись снимка в сессию. Сессию не коммитит."""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from db.shop_models import (
    AttributeValue,
    Brand,
    Category,
    CategoryAttribute,
    ProductModel,
    ReservationStatus,
    ShopBatch,
    ShopCity,
    ShopReservation,
    Variant,
    VariantValue,
)
from repositories.catalog_writer import CatalogWriter, Change
from services.import_schema import ImportRow, RowError, SheetSchema
from utils.sheet import iter_sheet_rows


@dataclass(frozen=True)
class ImportPreview:
    """Итог снимка листа. changes — строки «было → станет»."""

    created_count: int
    updated_count: int
    zeroed_count: int
    errors: list[RowError]
    changes: list[str]


class SheetImporter:
    """Разбирает CSV по схеме и приводит раздел города к листу.

    Скачивание таблицы — снаружи: сюда приходит уже текст.
    """

    def __init__(self, schema: SheetSchema, writer: CatalogWriter) -> None:
        self._schema = schema
        self._writer = writer
        # Снимок и обнуление идут в ту же сессию и тот же город, что и upsert.
        self._session: AsyncSession = writer._session
        self._city: ShopCity = writer._city

    async def preview(self, csv_text: str) -> ImportPreview:
        """Считает снимок внутри savepoint и откатывает его. База остаётся прежней."""
        async with self._session.begin_nested() as savepoint:
            result = await self._snapshot(csv_text)
            await savepoint.rollback()
        # Откат savepoint гасит строки в базе, но свежие объекты ещё лежат в сессии.
        self._session.expire_all()
        return result

    async def apply(self, csv_text: str) -> ImportPreview:
        """Пишет тот же снимок в текущую сессию. Коммит остаётся вызывающему."""
        return await self._snapshot(csv_text)

    def _column_maps(self) -> tuple[dict[str, str], dict[str, str]]:
        # Ключ ячейки — название столбца: parse_row ждёт «фирма», а не внутренний алиас.
        required = {title: title for title in self._schema.required}
        optional = {title: title for title in self._schema.optional}
        return required, optional

    async def _snapshot(self, csv_text: str) -> ImportPreview:
        required, optional = self._column_maps()
        _mapping, rows, error = iter_sheet_rows(csv_text, required, optional)
        if error is not None:
            # Шапку прочитать не вышло — раздел не трогаем, иначе пустой файл обнулит склад.
            return ImportPreview(0, 0, 0, [RowError(1, error)], [])

        created = 0
        updated = 0
        errors: list[RowError] = []
        changes: list[str] = []
        seen: set[int] = set()

        for row_num, cells in rows:
            parsed = self._schema.parse_row(row_num, cells)
            if isinstance(parsed, RowError):
                errors.append(parsed)
                continue
            for row in parsed:
                await self._writer.ensure_category(
                    row.category,
                    self._schema.section,
                    tuple(row.attributes),
                )
                result = await self._writer.upsert(row)
                variant_id = await self._variant_id(row)
                if variant_id is not None:
                    seen.add(variant_id)
                if isinstance(result, RowError):
                    errors.append(RowError(row_num, result.message))
                    continue
                if _price_or_qty_changed(result):
                    changes.append(_transition(_row_label(row), result))
                if result.created:
                    created += 1
                elif _price_or_qty_changed(result):
                    updated += 1

        zeroed = await self._zero_missing(seen, errors, changes)
        await self._session.flush()
        return ImportPreview(created, updated, zeroed, errors, changes)

    async def _variant_id(self, row: ImportRow) -> int | None:
        """Вариант, который строка листа уже нашла или только что создала.

        Нужен, чтобы обнуление не задело позицию, которая в листе есть,
        даже если upsert остановила защита брони.
        """
        category = await self._session.scalar(select(Category).where(Category.name == row.category))
        if category is None:
            return None
        brand = await self._session.scalar(select(Brand).where(Brand.name == row.brand))
        if brand is None:
            return None
        model = await self._session.scalar(
            select(ProductModel).where(
                ProductModel.category_id == category.id,
                ProductModel.brand_id == brand.id,
                ProductModel.name == row.model,
            )
        )
        if model is None:
            return None
        pairs: list[tuple[int, int]] = []
        for attr_name, raw_value in row.attributes.items():
            attribute = await self._session.scalar(
                select(CategoryAttribute).where(
                    CategoryAttribute.category_id == category.id,
                    CategoryAttribute.name == attr_name,
                )
            )
            if attribute is None:
                return None
            value = await self._session.scalar(
                select(AttributeValue).where(
                    AttributeValue.attribute_id == attribute.id,
                    AttributeValue.value == raw_value,
                )
            )
            if value is None:
                return None
            pairs.append((attribute.id, value.id))
        signature = CatalogWriter.variant_signature(pairs)
        variant = await self._session.scalar(
            select(Variant).where(Variant.model_id == model.id, Variant.signature == signature)
        )
        if variant is None:
            return None
        return variant.id

    async def _zero_missing(
        self,
        seen: set[int],
        errors: list[RowError],
        changes: list[str],
    ) -> int:
        """Остаток партий раздела, которых нет на листе, становится 0.

        Партию оставляем: на неё ссылаются брони. Ниже числа waiting не опускаем —
        ту же границу держит upsert.
        """
        stmt = (
            select(ShopBatch)
            .join(Variant, ShopBatch.variant_id == Variant.id)
            .join(ProductModel, Variant.model_id == ProductModel.id)
            .join(Category, ProductModel.category_id == Category.id)
            .where(
                Category.section == self._schema.section,
                ShopBatch.city_id == self._city.id,
            )
            .order_by(ShopBatch.id)
        )
        if seen:
            stmt = stmt.where(ShopBatch.variant_id.notin_(list(seen)))
        batches = (await self._session.scalars(stmt)).all()

        zeroed = 0
        for batch in batches:
            if batch.remaining_quantity == 0:
                continue
            held = await self._waiting(batch.id)
            label = await self._variant_label(batch.variant_id)
            if held > 0:
                errors.append(RowError(0, f"{label}: нет на листе, в бронях {held}"))
                continue
            old_qty = batch.remaining_quantity
            batch.remaining_quantity = 0
            zeroed += 1
            changes.append(f"{label}: {old_qty} → 0 шт")
        return zeroed

    async def _waiting(self, batch_id: int) -> int:
        """Сколько штук держат брони waiting. Проданные и отменённые не держат."""
        held = await self._session.scalar(
            select(func.coalesce(func.sum(ShopReservation.quantity), 0)).where(
                ShopReservation.batch_id == batch_id,
                ShopReservation.status == ReservationStatus.WAITING,
            )
        )
        return int(held or 0)

    async def _variant_label(self, variant_id: int) -> str:
        brand, model = (
            await self._session.execute(
                select(Brand.name, ProductModel.name)
                .join(ProductModel, ProductModel.brand_id == Brand.id)
                .join(Variant, Variant.model_id == ProductModel.id)
                .where(Variant.id == variant_id)
            )
        ).one()
        attrs = (
            await self._session.execute(
                select(CategoryAttribute.name, AttributeValue.value)
                .join(VariantValue, VariantValue.attribute_id == CategoryAttribute.id)
                .join(AttributeValue, AttributeValue.id == VariantValue.value_id)
                .where(VariantValue.variant_id == variant_id)
                .order_by(CategoryAttribute.position, CategoryAttribute.id)
            )
        ).all()
        return _label(brand, model, [(name, value) for name, value in attrs])


def _price_or_qty_changed(change: Change) -> bool:
    return change.created or change.old_qty != change.new_qty or change.old_price != change.new_price


def _row_label(row: ImportRow) -> str:
    return _label(row.brand, row.model, list(row.attributes.items()))


def _label(brand: str, model: str, attrs: list[tuple[str, str]]) -> str:
    base = f"{brand} {model}"
    if not attrs:
        return base
    tail = ", ".join(f"{name} {value}" for name, value in attrs)
    return f"{base}, {tail}"


def _transition(label: str, change: Change) -> str:
    return (
        f"{label}: {change.old_qty} → {change.new_qty} шт, "
        f"{change.old_price} → {change.new_price} ₽"
    )
