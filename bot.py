import asyncio
import logging

from aiogram import Bot, Dispatcher
from aiogram.exceptions import TelegramNetworkError, TelegramUnauthorizedError
from aiogram.fsm.storage.memory import MemoryStorage

from config import settings
from db.shop_engine import init_shop_db
from handlers.catalog import router as catalog_router
from handlers.common import router as common_router
from handlers.menu import router as menu_router
from handlers.orders import router as orders_router
from handlers.owner import router as owner_router
from handlers.reviews import router as reviews_router
from handlers.service import router as service_router
from handlers.shop import router as shop_router
from handlers.used import router as used_router
from middlewares.db import DbSessionMiddleware

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)


async def main() -> None:
    await init_shop_db()

    bot = Bot(token=settings.bot_token)
    dp = Dispatcher(storage=MemoryStorage())
    dp.update.middleware(DbSessionMiddleware())
    dp.include_router(common_router)
    dp.include_router(owner_router)
    dp.include_router(orders_router)
    # Раньше used: «Списать по номеру» забирает сервис, пока старый woff живёт в used.
    dp.include_router(service_router)
    # Раньше used и shop: «‹», «›» и «Выйти» лента берёт только в своих состояниях,
    # а «Отзывы» должна открываться раньше витрины.
    dp.include_router(reviews_router)
    dp.include_router(used_router)
    # Раньше shop: кнопки «Клюшки», «Форма» и «Аксессуары» разбирает каталог.
    dp.include_router(catalog_router)
    dp.include_router(shop_router)
    dp.include_router(menu_router)

    logger.info("Бот запущен (polling)")
    try:
        await dp.start_polling(bot)
    except TelegramNetworkError:
        logger.error(
            "Нет доступа к api.telegram.org. "
            "Проверь интернет или VPN (Telegram часто недоступен без него)."
        )
    except TelegramUnauthorizedError:
        logger.error("Неверный BOT_TOKEN. Проверь .env и токен у BotFather.")


if __name__ == "__main__":
    asyncio.run(main())
