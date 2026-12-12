"""Импорт листа: превью в savepoint и запись снимка в сессию. Сессию не коммитит."""

from __future__ import annotations

import difflib
from dataclasses import dataclass, field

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
from repositories.catalog_writer import CatalogWriter, CategorySectionError, Change
from services.import_history import ImportHistoryService
from services.import_schema import (
    STANDARD,
    STICKS_CATEGORY,
    ImportRow,
    RowError,
    SheetSchema,
    canonical_category,
)
from utils.sheet import iter_sheet_rows, normalize_name


@dataclass(frozen=True)
class ImportPreview:
    """Итог снимка листа. changes — строки «было → станет»."""

    created_count: int
    updated_count: int
    zeroed_count: int
    errors: list[RowError]
    changes: list[str]
    new_categories: list[str] = field(default_factory=list)
    typo_hints: list[tuple[str, str]] = field(default_factory=list)


async def category_warnings(
    writer: CatalogWriter,
    names: list[str],
) -> tuple[list[str], list[tuple[str, str]]]:
    """Новые имена листа и подсказки, если рядом есть активная категория.

    Имя новое, когда find_category ничего не нашёл или нашёл архив.
    Подсказка — (имя с листа, исходное имя активной категории):
    одно ближайшее совпадение при сходстве не ниже 0.75.
    """
    active = (
        await writer._session.scalars(
            select(Category)
            .where(Category.archived_at.is_(None))
            .order_by(Category.position, Category.id)
        )
    ).all()
    original_name = {normalize_name(category.name): category.name for category in active}
    keys = [normalize_name(category.name) for category in active]

    new_categories: list[str] = []
    typo_hints: list[tuple[str, str]] = []
    for name in names:
        found = await writer.find_category(name)
        if found is not None and found.archived_at is None:
            continue
        new_categories.append(name)
        matches = difflib.get_close_matches(normalize_name(name), keys, n=1, cutoff=0.75)
        if matches:
            typo_hints.append((name, original_name[matches[0]]))
    return new_categories, typo_hints


# Подписи разделов, как в кабинете импорта.
_SHEET_TITLES = {
    "sticks": "Клюшки",
    "gear": "Форма",
    "accessories": "Аксессуары",
}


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

    async def apply(self, csv_text: str, applied_by: int | None = None) -> ImportPreview:
        """Пишет тот же снимок в текущую сессию. Коммит остаётся вызывающему.

        Если остаток или цена партий изменились, снимок до правки кладётся в историю.
        applied_by — кто применил лист; без него в историю пишется 0.
        """
        result = await self._snapshot(csv_text)
        if self._created_batch_ids or self._updated_batches:
            await ImportHistoryService(self._session).record_import(
                applied_by=applied_by or 0,
                sheet_name=_SHEET_TITLES.get(self._schema.section, self._schema.section),
                summary=_import_summary(result),
                created_batch_ids=self._created_batch_ids,
                updated_batches=self._updated_batches,
                mode="sync",
            )
        return result

    def _column_maps(self) -> tuple[dict[str, str], dict[str, str]]:
        # Ключ ячейки — название столбца: parse_row ждёт «фирма», а не внутренний алиас.
        required = {title: title for title in self._schema.required}
        optional = {title: title for title in self._schema.optional}
        return required, optional

    async def _snapshot(self, csv_text: str) -> ImportPreview:
        self._created_batch_ids: list[int] = []
        self._updated_batches: list[dict[str, int]] = []
        self._snapshot_ids: set[int] = set()
        required, optional = self._column_maps()
        _mapping, rows, error = iter_sheet_rows(csv_text, required, optional)
        if error is not None:
            # Шапку прочитать не вышло — раздел не трогаем, иначе пустой файл обнулит склад.
            return ImportPreview(0, 0, 0, [RowError(1, error)], [])
        if not rows:
            # Одна шапка — снимок пустой, обнуление выкосило бы весь раздел.
            return ImportPreview(
                0, 0, 0, [RowError(1, "лист пустой: только заголовок — раздел не трогаю")], []
            )

        parsed_rows = [
            (row_num, cells, self._schema.parse_row(row_num, cells))
            for row_num, cells in rows
        ]
        # «Стандарт» рядом с чёрным или белым не говорит, какой остаток писать.
        conflicts = _standard_color_conflicts(parsed_rows)

        created = 0
        updated = 0
        errors: list[RowError] = []
        changes: list[str] = []
        seen: set[int] = set()
        # Вариант → номер строки, которую не записали. Обнуление этот вариант пропускает.
        protected: dict[int, int] = {}

        # До ensure_category: после него опечатка уже лежит в базе и не считается новой.
        category_names: list[str] = []
        seen_categories: set[str] = set()
        for _row_num, _cells, parsed in parsed_rows:
            if isinstance(parsed, RowError):
                continue
            for row in parsed:
                if row.category in seen_categories:
                    continue
                seen_categories.add(row.category)
                category_names.append(row.category)
        new_categories, typo_hints = await category_warnings(self._writer, category_names)

        for row_num, cells, parsed in parsed_rows:
            if isinstance(parsed, RowError):
                errors.append(parsed)
                await self._protect_failed_row(cells, row_num, protected)
                continue
            for index, row in enumerate(parsed):
                if (row_num, index) in conflicts:
                    errors.append(RowError(row_num, "у модели есть цвета, укажите цвет"))
                    await self._protect_rejected_row(row, row_num, protected)
                    continue
                # Чужой раздел — ошибка этой строки. Остальные строки листа пишутся дальше.
                try:
                    await self._writer.ensure_category(
                        row.category,
                        self._schema.section,
                        tuple(row.attributes),
                    )
                    result = await self._writer.upsert(row)
                except CategorySectionError as exc:
                    errors.append(RowError(row_num, str(exc)))
                    continue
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
                self._note_upsert(variant_id, result, changes, _row_label(row))

        if not seen and errors:
            # Лист сломан целиком: пустой снимок нельзя считать «всё распродано».
            errors.append(RowError(0, "ни одна строка не прочиталась — обнуление пропущено"))
            zeroed = 0
        else:
            zeroed = await self._zero_missing(seen, protected, errors, changes)
        await self._session.flush()
        return ImportPreview(
            created,
            updated,
            zeroed,
            errors,
            changes,
            new_categories,
            typo_hints,
        )

    async def _protect_failed_row(
        self,
        cells: dict[str, str],
        row_num: int,
        protected: dict[int, int],
    ) -> None:
        """Строка не разобралась — уже лежащие варианты её модели не обнуляем."""
        identity = self._failed_identity(cells)
        if identity is None:
            return
        category_name, brand_name, model_name = identity
        for variant_id in await self._model_variant_ids(category_name, brand_name, model_name):
            protected.setdefault(variant_id, row_num)

    async def _protect_rejected_row(
        self,
        row: ImportRow,
        row_num: int,
        protected: dict[int, int],
    ) -> None:
        """Строку со «Стандарт» отклонили. Уже лежащий вариант этой строки не обнуляем."""
        variant_id = await self._variant_id(row)
        if variant_id is not None:
            protected.setdefault(variant_id, row_num)

    def _failed_identity(self, cells: dict[str, str]) -> tuple[str, str, str] | None:
        """Категория, фирма и модель из ячеек, когда по ним можно узнать модель.

        Пустая модель формы — «Стандарт», как при успешном разборе.
        У аксессуаров модель — столбец «наименование», категория — из строки.
        У клюшек категория одна на лист, отдельного столбца нет.
        Нет фирмы или обязательной модели — модель не угадать.
        """
        brand = cells.get("фирма", "").strip()
        if not brand:
            return None

        if "наименование" in self._schema.required:
            name = cells.get("наименование", "").strip()
            if not name:
                return None
            raw_category = cells.get("категория", "").strip()
            if not raw_category:
                return None
            return canonical_category(raw_category), brand, name

        if "категория" in self._schema.required:
            raw_category = cells.get("категория", "").strip()
            if not raw_category:
                return None
            # Пустой необязательный столбец «модель» в каталоге называется «Стандарт».
            model = cells.get("модель", "").strip() or STANDARD
            return canonical_category(raw_category), brand, model

        if self._schema.section != "sticks":
            return None
        model = cells.get("модель", "").strip()
        if not model:
            return None
        return STICKS_CATEGORY, brand, model

    async def _model_variant_ids(
        self,
        category_name: str,
        brand_name: str,
        model_name: str,
    ) -> list[int]:
        category = await self._writer.find_category(category_name)
        if category is None:
            return []
        brand = await self._session.scalar(select(Brand).where(Brand.name == brand_name))
        if brand is None:
            return []
        model = await self._session.scalar(
            select(ProductModel).where(
                ProductModel.category_id == category.id,
                ProductModel.brand_id == brand.id,
                ProductModel.name == model_name,
            )
        )
        if model is None:
            return []
        found = await self._session.scalars(select(Variant.id).where(Variant.model_id == model.id))
        return list(found)

    async def _variant_id(self, row: ImportRow) -> int | None:
        """Вариант, который строка листа уже нашла или только что создала.

        Нужен, чтобы обнуление не задело позицию, которая в листе есть,
        даже если upsert остановила защита брони.
        """
        category = await self._writer.find_category(row.category)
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
        protected: dict[int, int],
        errors: list[RowError],
        changes: list[str],
    ) -> int:
        """Остаток партий своего листа, которых нет в снимке, становится 0.

        schema.owns оставляет чужие категории раздела: лист «Клюшки» не трогает
        «Вратарские клюшки». Партию с бронями waiting не опускаем ниже их числа —
        ту же границу держит upsert. Вариант из protected на листе был, но строка
        не записалась: остаток прежний, в ошибки пишем номер этой строки.
        """
        stmt = (
            select(ShopBatch, Category.name)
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
        batches = (await self._session.execute(stmt)).all()

        zeroed = 0
        for batch, category_name in batches:
            if not self._schema.owns(category_name):
                continue
            if batch.remaining_quantity == 0:
                continue
            if batch.variant_id in protected:
                row_num = protected[batch.variant_id]
                label = await self._variant_label(batch.variant_id)
                errors.append(RowError(row_num, f"{label}: не изменено: ошибка в строке {row_num}"))
                continue
            held = await self._waiting(batch.id)
            label = await self._variant_label(batch.variant_id)
            if held > 0:
                errors.append(RowError(0, f"{label}: нет на листе, в бронях {held}"))
                continue
            old_qty = batch.remaining_quantity
            old_price = int(batch.sell_price)
            batch.remaining_quantity = 0
            zeroed += 1
            changes.append(f"{label}: {old_qty} → 0 шт")
            self._note_zero(batch.id, old_qty, old_price)
        return zeroed

    def _note_upsert(
        self,
        variant_id: int | None,
        result: Change,
        changes: list[str],
        label: str,
    ) -> None:
        """Новая партия — в created. У изменённой и у срезанных соседей помним остаток и цену.

        batch_id берём из result: при нескольких партиях варианта запрос без
        порядка вернёт не ту. Цена соседа не меняется, поэтому в снимке она
        и до, и после, а в changes только штуки: «label: было → стало шт».
        """
        if variant_id is None:
            return
        batch_id = result.batch_id
        if batch_id and batch_id not in self._snapshot_ids:
            if result.created:
                self._created_batch_ids.append(batch_id)
                self._snapshot_ids.add(batch_id)
            elif result.old_qty != result.new_qty or result.old_price != result.new_price:
                self._updated_batches.append(
                    {
                        "batch_id": batch_id,
                        "old_qty": result.old_qty,
                        "old_price": result.old_price,
                        "new_qty": result.new_qty,
                        "new_price": result.new_price,
                    }
                )
                self._snapshot_ids.add(batch_id)
        for sibling_id, old_qty, new_qty, price in result.siblings:
            if sibling_id in self._snapshot_ids:
                continue
            self._updated_batches.append(
                {
                    "batch_id": sibling_id,
                    "old_qty": old_qty,
                    "old_price": price,
                    "new_qty": new_qty,
                    "new_price": price,
                }
            )
            self._snapshot_ids.add(sibling_id)
            changes.append(f"{label}: {old_qty} → {new_qty} шт")

    def _note_zero(self, batch_id: int, old_qty: int, old_price: int) -> None:
        """Партия пропала с листа: было — остаток и цена, стало — 0 шт по той же цене."""
        if batch_id in self._snapshot_ids:
            return
        self._updated_batches.append(
            {
                "batch_id": batch_id,
                "old_qty": old_qty,
                "old_price": old_price,
                "new_qty": 0,
                "new_price": old_price,
            }
        )
        self._snapshot_ids.add(batch_id)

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


def _standard_color_conflicts(
    parsed_rows: list[tuple[int, dict[str, str], list[ImportRow] | RowError]],
) -> set[tuple[int, int]]:
    """(номер строки, индекс позиции) со цветом «Стандарт», если у модели есть и настоящий цвет.

    Модель — категория, фирма и модель. Пустой цвет в каталоге называется «Стандарт».
    """
    grouped: dict[tuple[str, str, str], list[tuple[int, int, str]]] = {}
    for row_num, _cells, parsed in parsed_rows:
        if isinstance(parsed, RowError):
            continue
        for index, row in enumerate(parsed):
            if "Цвет" not in row.attributes:
                continue
            color = row.attributes["Цвет"]
            grouped.setdefault((row.category, row.brand, row.model), []).append(
                (row_num, index, color)
            )

    rejected: set[tuple[int, int]] = set()
    for items in grouped.values():
        has_real = any(color != STANDARD for _row_num, _index, color in items)
        has_standard = any(color == STANDARD for _row_num, _index, color in items)
        if not (has_real and has_standard):
            continue
        for row_num, index, color in items:
            if color == STANDARD:
                rejected.add((row_num, index))
    return rejected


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


def _import_summary(result: ImportPreview) -> str:
    return (
        f"создано {result.created_count} / "
        f"обновлено {result.updated_count} / "
        f"обнулено {result.zeroed_count}"
    )


def _transition(label: str, change: Change) -> str:
    return (
        f"{label}: {change.old_qty} → {change.new_qty} шт, "
        f"{change.old_price} → {change.new_price} ₽"
    )
