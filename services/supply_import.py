"""Поступление из листа: прибавляет штуки к партии той же цены. Сессию не коммитит."""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from repositories.catalog_writer import CatalogWriter, CategorySectionError, SupplyChange
from services.import_history import ImportHistoryService
from services.import_schema import ImportRow, RowError, SheetSchema
from services.sheet_import import (
    ImportPreview,
    _SHEET_TITLES,
    _row_label,
    _standard_color_conflicts,
    category_warnings,
)
from utils.sheet import iter_sheet_rows


class SupplyImporter:
    """Разбирает CSV по схеме и прибавляет штуки. Скачивание таблицы — снаружи.

    Чужие партии не обнуляет. Повтор варианта и цены в одном листе складывается
    до записи: иначе вторая строка той же партии в снимке истории потеряется.
    """

    def __init__(self, schema: SheetSchema, writer: CatalogWriter) -> None:
        self._schema = schema
        self._writer = writer
        # Превью и история идут в ту же сессию, что и add_supply.
        self._session: AsyncSession = writer._session

    async def preview(self, csv_text: str) -> ImportPreview:
        """Считает поступление внутри savepoint и откатывает его. База остаётся прежней."""
        async with self._session.begin_nested() as savepoint:
            result = await self._receive(csv_text)
            await savepoint.rollback()
        # Откат savepoint гасит строки в базе, но свежие объекты ещё лежат в сессии.
        self._session.expire_all()
        return result

    async def apply(self, csv_text: str, applied_by: int | None = None) -> ImportPreview:
        """Пишет поступление в текущую сессию. Коммит остаётся вызывающему.

        Если появились новые партии или пополнены старые, снимок кладётся в историю.
        applied_by — кто применил лист; без него в историю пишется 0.
        """
        result = await self._receive(csv_text)
        if self._created_batch_ids or self._added_batches:
            await ImportHistoryService(self._session).record_supply(
                applied_by=applied_by or 0,
                sheet_name=_SHEET_TITLES[self._schema.section],
                summary=_supply_summary(self._added_qty, result.created_count),
                created_batch_ids=self._created_batch_ids,
                added_batches=self._added_batches,
            )
        return result

    def _column_maps(self) -> tuple[dict[str, str], dict[str, str]]:
        # Ключ ячейки — название столбца: parse_row ждёт «фирма», а не внутренний алиас.
        required = {title: title for title in self._schema.required}
        optional = {title: title for title in self._schema.optional}
        return required, optional

    async def _receive(self, csv_text: str) -> ImportPreview:
        self._created_batch_ids: list[int] = []
        self._added_batches: list[dict[str, int]] = []
        self._added_qty = 0
        required, optional = self._column_maps()
        _mapping, rows, error = iter_sheet_rows(csv_text, required, optional)
        if error is not None:
            # Шапку прочитать не вышло — склад не трогаем и в историю не пишем.
            return ImportPreview(0, 0, 0, [RowError(1, error)], [])
        if not rows:
            return ImportPreview(
                0,
                0,
                0,
                [RowError(1, "лист пустой: только заголовок — раздел не трогаю")],
                [],
            )

        parsed_rows = [
            (row_num, cells, self._schema.parse_row(row_num, cells))
            for row_num, cells in rows
        ]
        conflicts = _standard_color_conflicts(parsed_rows)
        # До ensure_category: после него опечатка уже лежит в базе и не считается новой.
        new_categories, typo_hints = await category_warnings(
            self._writer,
            _category_names(parsed_rows),
        )

        errors: list[RowError] = []
        accepted: list[tuple[int, ImportRow]] = []
        for row_num, _cells, parsed in parsed_rows:
            if isinstance(parsed, RowError):
                errors.append(parsed)
                continue
            for index, row in enumerate(parsed):
                if (row_num, index) in conflicts:
                    errors.append(RowError(row_num, "у модели есть цвета, укажите цвет"))
                    continue
                accepted.append((row_num, row))

        if not accepted:
            errors.append(RowError(0, "ни одна строка не прочиталась — поступление пропущено"))
            return ImportPreview(0, 0, 0, errors, [], new_categories, typo_hints)

        created = 0
        updated = 0
        changes: list[str] = []
        for row_num, row in _sum_same_price(accepted):
            try:
                await self._writer.ensure_category(
                    row.category,
                    self._schema.section,
                    tuple(row.attributes),
                )
                result = await self._writer.add_supply(row)
            except CategorySectionError as exc:
                errors.append(RowError(row_num, str(exc)))
                continue
            if isinstance(result, RowError):
                errors.append(RowError(row_num, result.message))
                continue
            changes.append(_supply_line(row, result))
            self._added_qty += result.added_qty
            if result.created:
                created += 1
                self._created_batch_ids.append(result.batch_id)
            else:
                updated += 1
                self._added_batches.append({"batch_id": result.batch_id, "qty": result.added_qty})
        await self._session.flush()
        return ImportPreview(
            created,
            updated,
            0,
            errors,
            changes,
            new_categories,
            typo_hints,
        )


def _category_names(
    parsed_rows: list[tuple[int, dict[str, str], list[ImportRow] | RowError]],
) -> list[str]:
    names: list[str] = []
    seen: set[str] = set()
    for _row_num, _cells, parsed in parsed_rows:
        if isinstance(parsed, RowError):
            continue
        for row in parsed:
            if row.category in seen:
                continue
            seen.add(row.category)
            names.append(row.category)
    return names


def _sum_same_price(rows: list[tuple[int, ImportRow]]) -> list[tuple[int, ImportRow]]:
    """Складывает количество одинаковых (вариант, цена) в порядке первой строки.

    Вариант — категория, фирма, модель и набор полей. Другая цена — другая партия,
    её строки не смешиваются с этой.
    """
    merged: dict[tuple[object, ...], tuple[int, ImportRow]] = {}
    for row_num, row in rows:
        key = (
            row.category,
            row.brand,
            row.model,
            tuple(sorted(row.attributes.items())),
            row.price,
        )
        found = merged.get(key)
        if found is None:
            merged[key] = (row_num, row)
            continue
        first_num, first = found
        merged[key] = (
            first_num,
            ImportRow(
                category=first.category,
                brand=first.brand,
                model=first.model,
                attributes=dict(first.attributes),
                quantity=first.quantity + row.quantity,
                price=first.price,
            ),
        )
    return list(merged.values())


def _supply_line(row: ImportRow, change: SupplyChange) -> str:
    return (
        f"{_row_label(row)}: +{change.added_qty} шт "
        f"(было {change.old_qty} → стало {change.new_qty}), {change.price} ₽"
    )


def _supply_summary(total_qty: int, created_count: int) -> str:
    return f"📥 +{total_qty} шт / новых партий {created_count}"
