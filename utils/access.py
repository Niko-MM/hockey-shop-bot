from aiogram import F, Router

from config import settings


def admin_only(router: Router) -> Router:
    """Сообщения и кнопки роутера видят только ADMIN_IDS. Чужие апдейты идут дальше по роутерам."""
    is_admin = F.from_user.id.in_(settings.admin_ids)
    router.message.filter(is_admin)
    router.callback_query.filter(is_admin)
    return router
