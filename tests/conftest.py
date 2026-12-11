import sys
from pathlib import Path

import pytest
import pytest_asyncio
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

# pytest кладёт в sys.path папку tests, а пакет db лежит в корне проекта.
_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from db.shop_models import ShopBase
from db.shop_seed import seed_shop_categories


@pytest.hookimpl(tryfirst=True)
def pytest_configure(config: pytest.Config) -> None:
    """Цикл фикстур — на каждый тест. Иначе pytest-asyncio печатает предупреждение на каждом прогоне."""
    config._inicache["asyncio_default_fixture_loop_scope"] = "function"


@pytest_asyncio.fixture(loop_scope="function")
async def shop_session():
    """Пустая витрина в памяти: таблицы, одиннадцать категорий, внешние ключи включены."""
    engine = create_async_engine(
        "sqlite+aiosqlite:///:memory:",
        # Иначе каждое соединение — своя пустая память, и сессия не видит таблицы.
        poolclass=StaticPool,
    )

    @event.listens_for(engine.sync_engine, "connect")
    def _enable_sqlite_fk(dbapi_connection, _connection_record) -> None:
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    try:
        async with engine.begin() as connection:
            await connection.run_sync(ShopBase.metadata.create_all)

        session_maker = async_sessionmaker(
            engine,
            class_=AsyncSession,
            expire_on_commit=False,
        )
        async with session_maker() as session:
            await seed_shop_categories(session)
            await session.commit()
            yield session
    finally:
        await engine.dispose()
