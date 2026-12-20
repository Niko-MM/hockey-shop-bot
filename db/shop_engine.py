import sqlite3
from datetime import datetime
from pathlib import Path

from sqlalchemy import event, inspect, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from db.shop_models import ShopBase
from db.shop_seed import seed_shop_categories

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SHOP_DB_PATH = PROJECT_ROOT / "data" / "shop.db"

shop_engine = create_async_engine(
    f"sqlite+aiosqlite:///{SHOP_DB_PATH.resolve()}",
    echo=False,
)


@event.listens_for(shop_engine.sync_engine, "connect")
def _enable_sqlite_fk(dbapi_connection, _connection_record) -> None:
    """Включает связи между таблицами. Без этого SQLite не проверяет внешние ключи."""
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA foreign_keys=ON")
    cursor.execute("PRAGMA busy_timeout=10000")
    cursor.execute("PRAGMA journal_mode=WAL")
    cursor.close()


shop_session_maker = async_sessionmaker(
    shop_engine,
    class_=AsyncSession,
    expire_on_commit=False,
)


def _backup_shop_db() -> None:
    """Снимок data/shop.db в data/backup перед миграцией схемы.

    Имя как у прежних копий: shop-ГГГГММДД-ЧЧММ.db. Снимок нужен, если нет таблицы
    import_history, колонки categories.archived_at или у used_sticks нет created_by.
    Нет таблицы used_sticks — не повод для снимка. Повтор не нужен, если файла базы
    нет, схема уже на месте или свежая копия не старше самой базы.
    """
    if not SHOP_DB_PATH.is_file():
        return
    with sqlite3.connect(SHOP_DB_PATH) as connection:
        has_import_history = connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'import_history'"
        ).fetchone()
        category_columns = {row[1] for row in connection.execute("PRAGMA table_info(categories)")}
        has_used_sticks = connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'used_sticks'"
        ).fetchone()
        used_columns = {row[1] for row in connection.execute("PRAGMA table_info(used_sticks)")}
    if (
        has_import_history
        and "archived_at" in category_columns
        and (not has_used_sticks or "created_by" in used_columns)
    ):
        return
    backup_dir = SHOP_DB_PATH.parent / "backup"
    backup_dir.mkdir(parents=True, exist_ok=True)
    source_mtime = SHOP_DB_PATH.stat().st_mtime
    if any(
        path.is_file() and path.stat().st_mtime >= source_mtime
        for path in backup_dir.glob("shop-*.db")
    ):
        return
    stamp = datetime.now().strftime("%Y%m%d-%H%M")
    target = backup_dir / f"shop-{stamp}.db"
    if target.exists():
        return
    # backup API, а не копия файла: иначе в снимок не попадут данные из shop.db-wal.
    src = sqlite3.connect(SHOP_DB_PATH)
    dst = sqlite3.connect(target)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()


def _migrate_shop_schema(sync_conn) -> None:
    """Повторный запуск безопасен: колонки и заявки добавляет, только если их ещё нет.

    Таблицы reviews, review_photos и import_history создаёт create_all
    (CREATE TABLE IF NOT EXISTS).
    """
    # Таблицы ещё нет — фото переносим один раз. Иначе очищенные снимки вернулись бы.
    fresh = not inspect(sync_conn).has_table("model_photos")
    # Покупателей копируем один раз, чтобы список не был пустым. Повтор не возвращает удалённых.
    fresh_users = not inspect(sync_conn).has_table("bot_users")
    ShopBase.metadata.create_all(sync_conn)
    if fresh:
        sync_conn.execute(
            text(
                "INSERT INTO model_photos (model_id, value_id, file_id, position) "
                "SELECT id, NULL, photo_file_id, 0 FROM models "
                "WHERE photo_file_id IS NOT NULL"
            )
        )
        sync_conn.execute(
            text(
                "INSERT INTO model_photos (model_id, value_id, file_id, position) "
                "SELECT model_id, value_id, file_id, 0 FROM model_color_photos"
            )
        )
    if fresh_users:
        customer_columns = {
            column["name"] for column in inspect(sync_conn).get_columns("customers")
        }
        # created_at в customers нет — оба времени ставим сейчас. Если колонка появится, берём её.
        if "created_at" in customer_columns:
            sync_conn.execute(
                text(
                    "INSERT OR IGNORE INTO bot_users "
                    "(telegram_id, full_name, username, first_seen_at, last_seen_at) "
                    "SELECT telegram_id, name, username, "
                    "COALESCE(created_at, CURRENT_TIMESTAMP), "
                    "COALESCE(created_at, CURRENT_TIMESTAMP) FROM customers"
                )
            )
        else:
            sync_conn.execute(
                text(
                    "INSERT OR IGNORE INTO bot_users "
                    "(telegram_id, full_name, username, first_seen_at, last_seen_at) "
                    "SELECT telegram_id, name, username, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP "
                    "FROM customers"
                )
            )
    category_columns = {column["name"] for column in inspect(sync_conn).get_columns("categories")}
    if "is_hidden" not in category_columns:
        sync_conn.execute(
            text("ALTER TABLE categories ADD COLUMN is_hidden BOOLEAN NOT NULL DEFAULT 0")
        )
    if "section" not in category_columns:
        sync_conn.execute(
            text("ALTER TABLE categories ADD COLUMN section VARCHAR(20) NOT NULL DEFAULT 'gear'")
        )
        sync_conn.execute(text("UPDATE categories SET section = 'gear'"))
        sync_conn.execute(text("UPDATE categories SET section = 'sticks' WHERE name = 'Клюшки'"))
        sync_conn.execute(
            text("UPDATE categories SET section = 'accessories' WHERE name = 'Аксессуары'")
        )
    if "archived_at" not in category_columns:
        sync_conn.execute(text("ALTER TABLE categories ADD COLUMN archived_at DATETIME"))
    columns = {column["name"] for column in inspect(sync_conn).get_columns("used_order_notices")}
    if "order_id" not in columns:
        sync_conn.execute(
            text("ALTER TABLE used_order_notices ADD COLUMN order_id INTEGER REFERENCES used_orders(id)")
        )
    used_columns = {c["name"] for c in inspect(sync_conn).get_columns("used_sticks")}
    if "created_by" not in used_columns:
        sync_conn.execute(text("ALTER TABLE used_sticks ADD COLUMN created_by BIGINT"))
    sync_conn.execute(
        text(
            "INSERT INTO used_orders (stick_id, status, created_at) "
            "SELECT s.id, 'waiting', CURRENT_TIMESTAMP FROM used_sticks s "
            "WHERE s.status = 'reserved' AND NOT EXISTS ("
            "SELECT 1 FROM used_orders o WHERE o.stick_id = s.id AND o.status = 'waiting')"
        )
    )
    sync_conn.execute(
        text(
            "UPDATE used_order_notices SET order_id = ("
            "SELECT o.id FROM used_orders o "
            "WHERE o.stick_id = used_order_notices.stick_id AND o.status = 'waiting') "
            "WHERE order_id IS NULL AND EXISTS ("
            "SELECT 1 FROM used_orders o "
            "WHERE o.stick_id = used_order_notices.stick_id AND o.status = 'waiting')"
        )
    )
    reservation_columns = {column["name"] for column in inspect(sync_conn).get_columns("reservations")}
    if "order_no" not in reservation_columns:
        sync_conn.execute(text("ALTER TABLE reservations ADD COLUMN order_no INTEGER"))
    if "closed_by" not in reservation_columns:
        sync_conn.execute(text("ALTER TABLE reservations ADD COLUMN closed_by BIGINT"))
    notice_columns = {
        column["name"] for column in inspect(sync_conn).get_columns("reservation_notices")
    }
    if "body" not in notice_columns:
        sync_conn.execute(text("ALTER TABLE reservation_notices ADD COLUMN body VARCHAR(1024)"))
    if "kind" not in notice_columns:
        sync_conn.execute(text("ALTER TABLE reservation_notices ADD COLUMN kind VARCHAR(16)"))
    sync_conn.execute(
        text(
            "UPDATE reservations SET order_no = CASE "
            "WHEN admin_message_id IS NOT NULL THEN ("
            "SELECT MIN(r2.id) FROM reservations AS r2 "
            "WHERE r2.customer_id = reservations.customer_id "
            "AND r2.admin_chat_id IS reservations.admin_chat_id "
            "AND r2.admin_message_id = reservations.admin_message_id) "
            "ELSE id END "
            "WHERE order_no IS NULL"
        )
    )
    sync_conn.execute(
        text(
            "UPDATE category_attributes SET position = CASE name "
            "WHEN 'Хват' THEN 0 WHEN 'Загиб' THEN 1 WHEN 'Флекс' THEN 2 WHEN 'Цвет' THEN 3 END "
            "WHERE name IN ('Хват', 'Загиб', 'Флекс', 'Цвет') "
            "AND category_id IN (SELECT id FROM categories WHERE section = 'sticks')"
        )
    )
    # Следующий номер — выше уже занятых id б/у и order_no каталога.
    # Строку seq пишем один раз: повторный запуск её не сдвигает.
    sync_conn.execute(
        text(
            "INSERT INTO sqlite_sequence (name, seq) "
            "SELECT 'order_numbers', MAX("
            "COALESCE((SELECT MAX(id) FROM used_sticks), 0), "
            "COALESCE((SELECT MAX(order_no) FROM reservations), 0)) "
            "WHERE NOT EXISTS ("
            "SELECT 1 FROM sqlite_sequence WHERE name = 'order_numbers')"
        )
    )
    # Живые брони каталога с номером б/у клюшки получают новый номер.
    # Закрытые заказы (sold, cancelled) не трогаем.
    colliding = sync_conn.execute(
        text(
            "SELECT DISTINCT reservations.order_no FROM reservations "
            "JOIN used_sticks ON used_sticks.id = reservations.order_no "
            "WHERE reservations.status = 'waiting' "
            "ORDER BY reservations.order_no"
        )
    ).all()
    for (old_no,) in colliding:
        new_id = sync_conn.execute(
            text("INSERT INTO order_numbers (kind) VALUES ('shop') RETURNING id")
        ).scalar_one()
        sync_conn.execute(
            text(
                "UPDATE reservations SET order_no = :new_id "
                "WHERE status = 'waiting' AND order_no = :old_no"
            ),
            {"new_id": new_id, "old_no": old_no},
        )
    # Старые базы хранят категорию как «Трусы»; витрина и импорт теперь ждут «Шорты».
    has_trusy = sync_conn.execute(
        text("SELECT 1 FROM categories WHERE name = 'Трусы'")
    ).first()
    if has_trusy:
        has_shorty = sync_conn.execute(
            text("SELECT 1 FROM categories WHERE name = 'Шорты'")
        ).first()
        if not has_shorty:
            sync_conn.execute(
                text("UPDATE categories SET name = 'Шорты' WHERE name = 'Трусы'")
            )


async def init_shop_db() -> None:
    """Создаёт data/shop.db, таблицы и категории. Повторный запуск не затирает уже введённые товары."""
    SHOP_DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    _backup_shop_db()
    async with shop_engine.begin() as connection:
        await connection.run_sync(_migrate_shop_schema)
    async with shop_session_maker() as session:
        await seed_shop_categories(session)
        await session.commit()
