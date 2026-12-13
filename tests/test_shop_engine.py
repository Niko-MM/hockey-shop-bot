"""Перенос старых фото в model_photos выполняется один раз."""

import sqlite3

import pytest
from sqlalchemy import create_engine, event, text
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.orm import Session

import db.shop_engine
from db.shop_engine import _backup_shop_db, _enable_sqlite_fk, _migrate_shop_schema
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


def test_migrate_adds_used_created_by_once(tmp_path):
    """Старая клюшка получает пустой created_by, повторный запуск миграции не падает."""
    engine = create_engine(f"sqlite:///{tmp_path / 'shop.db'}")

    @event.listens_for(engine, "connect")
    def _enable_sqlite_fk(dbapi_connection, _connection_record) -> None:
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    try:
        ShopBase.metadata.create_all(engine)

        with sqlite3.connect(tmp_path / "shop.db") as raw:
            raw.execute("PRAGMA foreign_keys=OFF")
            raw.executescript(
                """
                CREATE TABLE used_sticks_old (
                    id INTEGER PRIMARY KEY,
                    kind VARCHAR(20) NOT NULL,
                    grip VARCHAR(20) NOT NULL,
                    price NUMERIC(10, 2) NOT NULL,
                    description VARCHAR(1000) NOT NULL,
                    status VARCHAR(20) NOT NULL,
                    created_at DATETIME NOT NULL
                );
                DROP TABLE used_sticks;
                ALTER TABLE used_sticks_old RENAME TO used_sticks;
                INSERT INTO used_sticks (
                    id, kind, grip, price, description, status, created_at
                ) VALUES (
                    1, 'player', 'left', 2500, 'старая', 'available', CURRENT_TIMESTAMP
                );
                """
            )

        with engine.begin() as connection:
            _migrate_shop_schema(connection)
        with engine.begin() as connection:
            _migrate_shop_schema(connection)

        with engine.connect() as connection:
            columns = {
                row[1] for row in connection.execute(text("PRAGMA table_info(used_sticks)"))
            }
            created_by = connection.execute(
                text("SELECT created_by FROM used_sticks WHERE id = 1")
            ).scalar_one()
        assert "created_by" in columns
        assert created_by is None
    finally:
        engine.dispose()


def test_backup_when_used_created_by_missing(tmp_path, monkeypatch):
    """Снимок делается, если в used_sticks ещё нет колонки created_by."""
    db_path = tmp_path / "shop.db"
    with sqlite3.connect(db_path) as connection:
        connection.execute("CREATE TABLE import_history (id INTEGER)")
        connection.execute("CREATE TABLE categories (id INTEGER, archived_at DATETIME)")
        connection.execute("CREATE TABLE used_sticks (id INTEGER)")
    monkeypatch.setattr(db.shop_engine, "SHOP_DB_PATH", db_path)

    _backup_shop_db()

    backups = list((tmp_path / "backup").glob("shop-*.db"))
    assert len(backups) == 1
    with sqlite3.connect(backups[0]) as connection:
        has_used_sticks = connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'used_sticks'"
        ).fetchone()
    assert has_used_sticks is not None


def test_no_backup_when_schema_current(tmp_path, monkeypatch):
    """Актуальная схема не порождает снимок."""
    db_path = tmp_path / "shop.db"
    with sqlite3.connect(db_path) as connection:
        connection.execute("CREATE TABLE import_history (id INTEGER)")
        connection.execute("CREATE TABLE categories (id INTEGER, archived_at DATETIME)")
        connection.execute("CREATE TABLE used_sticks (id INTEGER, created_by BIGINT)")
    monkeypatch.setattr(db.shop_engine, "SHOP_DB_PATH", db_path)

    _backup_shop_db()

    backup_dir = tmp_path / "backup"
    assert not backup_dir.exists() or not any(backup_dir.iterdir())
