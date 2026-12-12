"""Перенос старых фото в model_photos выполняется один раз."""

import pytest
from sqlalchemy import create_engine, event, text
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.orm import Session

from db.shop_engine import _enable_sqlite_fk, _migrate_shop_schema
from db.shop_models import (
    AttributeValue,
    Brand,
    Category,
    CategoryAttribute,
    ModelColorPhoto,
    ProductModel,
    ShopBase,
)


def _photos(engine) -> list[tuple]:
    with engine.connect() as connection:
        rows = connection.execute(
            text(
                "SELECT model_id, value_id, file_id, position "
                "FROM model_photos ORDER BY id"
            )
        )
        return [tuple(row) for row in rows]


def test_migrate_photos_once(tmp_path):
    """Общее фото и фото цвета переносятся в две строки и не возвращаются после очистки."""
    engine = create_engine(f"sqlite:///{tmp_path / 'shop.db'}")

    @event.listens_for(engine, "connect")
    def _enable_sqlite_fk(dbapi_connection, _connection_record) -> None:
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    try:
        old_tables = [
            table for table in ShopBase.metadata.sorted_tables if table.name != "model_photos"
        ]
        ShopBase.metadata.create_all(engine, tables=old_tables)

        with Session(engine) as session:
            category = Category(name="Клюшки", position=0)
            brand = Brand(name="Bauer")
            session.add_all([category, brand])
            session.flush()
            attribute = CategoryAttribute(category_id=category.id, name="Цвет", position=0)
            session.add(attribute)
            session.flush()
            color = AttributeValue(attribute_id=attribute.id, value="красный")
            session.add(color)
            session.flush()
            model = ProductModel(
                category_id=category.id,
                brand_id=brand.id,
                name="Vapor",
                photo_file_id="model-photo",
            )
            session.add(model)
            session.flush()
            session.add(
                ModelColorPhoto(model_id=model.id, value_id=color.id, file_id="color-photo")
            )
            session.commit()
            model_id = model.id
            color_id = color.id

        expected = [
            (model_id, None, "model-photo", 0),
            (model_id, color_id, "color-photo", 0),
        ]

        with engine.begin() as connection:
            _migrate_shop_schema(connection)
        assert _photos(engine) == expected

        with engine.begin() as connection:
            _migrate_shop_schema(connection)
        assert _photos(engine) == expected

        with engine.begin() as connection:
            connection.execute(text("DELETE FROM model_photos"))
        with engine.begin() as connection:
            _migrate_shop_schema(connection)
        assert _photos(engine) == []
    finally:
        engine.dispose()


@pytest.mark.asyncio
async def test_connect_enables_wal_and_busy_timeout(tmp_path):
    """Каждое соединение с базой магазина работает в WAL и ждёт блокировку 10 секунд."""
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'shop.db'}")
    event.listen(engine.sync_engine, "connect", _enable_sqlite_fk)
    try:
        async with engine.connect() as connection:
            journal_mode = (await connection.execute(text("PRAGMA journal_mode"))).scalar_one()
            busy_timeout = (await connection.execute(text("PRAGMA busy_timeout"))).scalar_one()
        assert journal_mode == "wal"
        assert busy_timeout == 10000
    finally:
        await engine.dispose()
