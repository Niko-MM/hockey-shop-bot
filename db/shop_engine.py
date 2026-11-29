from pathlib import Path

from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from db.shop_models import ShopBase
from db.shop_seed import seed_shop_categories, seed_shop_preview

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
    cursor.close()


shop_session_maker = async_sessionmaker(
    shop_engine,
    class_=AsyncSession,
    expire_on_commit=False,
)


async def init_shop_db() -> None:
    """Создаёт data/shop.db, таблицы и категории. Повторный запуск не затирает уже введённые товары."""
    SHOP_DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    async with shop_engine.begin() as connection:
        await connection.run_sync(ShopBase.metadata.create_all)
    async with shop_session_maker() as session:
        await seed_shop_categories(session)
        await seed_shop_preview(session)
        await session.commit()
