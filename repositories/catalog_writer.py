"""Запись каталога из строки импорта: лист — снимок остатка города. Сессию не коммитит."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from decimal import Decimal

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
from services.import_schema import ImportRow, RowError
from utils.sheet import normalize_name


@dataclass(frozen=True)
class Change:
    """Итог снимка одной позиции.

    created — партии этого варианта в городе ещё не было.
    Тогда old_qty и old_price равны нулю: сравнивать было не с чем.
    """

    created: bool
    old_qty: int
    new_qty: int
    old_price: int
    new_price: int


class CategorySectionError(Exception):
    """Категория уже есть в другом разделе. Импорт не переносит её между листами."""

    def __init__(self, name: str, section: str, expected: str) -> None:
        self.name = name
        self.section = section
        self.expected = expected
        super().__init__(f"категория «{name}» относится к разделу «{section}»")


class CatalogWriter:
    """Находит или создаёт бренд, модель, вариант и партию города.

    Повторный вызов перезаписывает остаток и цену, а не прибавляет штуки.
    """

    def __init__(self, session: AsyncSession, city: ShopCity) -> None:
        self._session = session
        self._city = city

    async def find_category(self, name: str) -> Category | None:
        """Категория с тем же именем без учёта регистра и лишних пробелов.

        Сравнение через normalize_name: lower() в SQLite не меняет кириллицу,
        поэтому «шлемы» не совпало бы с «Шлемы» в SQL.
        """
        key = normalize_name(name)
        rows = (
            await self._session.scalars(
                select(Category).order_by(Category.position, Category.id)
            )
        ).all()
        for category in rows:
            if normalize_name(category.name) == key:
                return category
        return None

    async def ensure_category(
        self,
        name: str,
        section: str,
        attributes: Iterable[str],
    ) -> Category:
        """Находит категорию или создаёт её с разделом и полями.

        Поиск без регистра. Порядок кнопок и скрытие уже существующей категории не меняет.
        Недостающие поля дописывает в конец, старые не двигает.
        Раздел найденной категории не меняет: другой раздел — CategorySectionError.
        """
        category = await self.find_category(name)
        if category is None:
            max_position = await self._session.scalar(select(func.max(Category.position)))
            position = 0 if max_position is None else int(max_position) + 1
            category = Category(name=name, position=position, section=section)
            self._session.add(category)
            await self._session.flush()
        elif category.section != section:
            raise CategorySectionError(category.name, category.section, section)

        existing = {
            item.name: item
            for item in (
                await self._session.scalars(
                    select(CategoryAttribute).where(CategoryAttribute.category_id == category.id)
                )
            ).all()
        }
        next_position = max((item.position for item in existing.values()), default=-1) + 1
        added = False
        for attr_name in attributes:
            if attr_name in existing:
                continue
            item = CategoryAttribute(
                category_id=category.id,
                name=attr_name,
                position=next_position,
            )
            self._session.add(item)
            existing[attr_name] = item
            next_position += 1
            added = True
        if added:
            await self._session.flush()
        return category

    async def upsert(self, row: ImportRow) -> Change | RowError:
        """Перезаписывает остаток и цену партии. Новую строку заводит с нуля.

        Если штук на листе меньше, чем в бронях waiting, партию не трогает
        и возвращает RowError. Номера строки у писателя нет, поэтому row_num равен 0.
        """
        category = await self.find_category(row.category)
        if category is None:
            return RowError(0, f"нет категории «{row.category}»")

        brand = await self._brand(row.brand)
        model = await self._model(category, brand, row.model)
        pairs: list[tuple[int, int]] = []
        for attr_name, raw_value in row.attributes.items():
            attribute = await self._session.scalar(
                select(CategoryAttribute).where(
                    CategoryAttribute.category_id == category.id,
                    CategoryAttribute.name == attr_name,
                )
            )
            if attribute is None:
                return RowError(0, f"нет поля «{attr_name}»")
            value = await self._value(attribute, raw_value)
            pairs.append((attribute.id, value.id))

        variant = await self._variant(model, pairs)
        batch, created = await self._batch(variant, row.price, row.quantity)
        if created:
            return Change(
                created=True,
                old_qty=0,
                new_qty=row.quantity,
                old_price=0,
                new_price=row.price,
            )

        held = await self._waiting_pieces(batch.id)
        if row.quantity < held:
            return RowError(0, f"на листе {row.quantity} шт, в бронях {held}")

        old_qty = batch.remaining_quantity
        old_price = int(Decimal(batch.sell_price))
        # Остаток не бывает больше прихода. Лист мог вырасти — поднимаем приход до него.
        if row.quantity > batch.quantity_in:
            batch.quantity_in = row.quantity
        batch.remaining_quantity = row.quantity
        batch.sell_price = Decimal(row.price)
        await self._session.flush()
        return Change(
            created=False,
            old_qty=old_qty,
            new_qty=row.quantity,
            old_price=old_price,
            new_price=row.price,
        )

    async def _waiting_pieces(self, batch_id: int) -> int:
        """Сколько штук держат брони со статусом waiting. Проданные и отменённые не считаются."""
        held = await self._session.scalar(
            select(func.coalesce(func.sum(ShopReservation.quantity), 0)).where(
                ShopReservation.batch_id == batch_id,
                ShopReservation.status == ReservationStatus.WAITING,
            )
        )
        return int(held or 0)

    @staticmethod
    def variant_signature(pairs: list[tuple[int, int]]) -> str:
        """Собирает подпись комбинации, чтобы одна и та же клюшка не заводилась дважды."""
        return "|".join(f"{attribute_id}:{value_id}" for attribute_id, value_id in sorted(pairs))

    async def _brand(self, name: str) -> Brand:
        brand = await self._session.scalar(select(Brand).where(Brand.name == name))
        if brand is None:
            brand = Brand(name=name)
            self._session.add(brand)
            await self._session.flush()
        return brand

    async def _value(self, attribute: CategoryAttribute, value: str) -> AttributeValue:
        item = await self._session.scalar(
            select(AttributeValue).where(
                AttributeValue.attribute_id == attribute.id,
                AttributeValue.value == value,
            )
        )
        if item is None:
            item = AttributeValue(attribute_id=attribute.id, value=value)
            self._session.add(item)
            await self._session.flush()
        return item

    async def _model(self, category: Category, brand: Brand, name: str) -> ProductModel:
        model = await self._session.scalar(
            select(ProductModel).where(
                ProductModel.category_id == category.id,
                ProductModel.brand_id == brand.id,
                ProductModel.name == name,
            )
        )
        if model is None:
            model = ProductModel(category_id=category.id, brand_id=brand.id, name=name)
            self._session.add(model)
            await self._session.flush()
        return model

    async def _variant(self, model: ProductModel, pairs: list[tuple[int, int]]) -> Variant:
        signature = self.variant_signature(pairs)
        variant = await self._session.scalar(
            select(Variant).where(Variant.model_id == model.id, Variant.signature == signature)
        )
        if variant is not None:
            return variant
        variant = Variant(model_id=model.id, signature=signature)
        self._session.add(variant)
        await self._session.flush()
        for attribute_id, value_id in pairs:
            self._session.add(
                VariantValue(
                    variant_id=variant.id,
                    attribute_id=attribute_id,
                    value_id=value_id,
                )
            )
        await self._session.flush()
        return variant

    async def _batch(
        self,
        variant: Variant,
        price: int,
        quantity: int,
    ) -> tuple[ShopBatch, bool]:
        """Одна партия на вариант и город. Существующую не меняет — снимок пишет upsert.

        Вторая величина — партия только что создана.
        """
        existing = await self._session.scalar(
            select(ShopBatch).where(
                ShopBatch.variant_id == variant.id,
                ShopBatch.city_id == self._city.id,
            )
        )
        if existing is not None:
            return existing, False
        batch = ShopBatch(
            variant_id=variant.id,
            city_id=self._city.id,
            sell_price=Decimal(price),
            quantity_in=quantity,
            remaining_quantity=quantity,
        )
        self._session.add(batch)
        await self._session.flush()
        return batch, True
