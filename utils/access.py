"""Роль пользователя и фильтры aiogram: владелец, админ, покупатель."""

from __future__ import annotations

from enum import Enum

from aiogram import Router
from aiogram.filters import BaseFilter
from aiogram.types import CallbackQuery, Message
from sqlalchemy.ext.asyncio import AsyncSession

from config import settings
from repositories.admins import AdminRepository


class Role(str, Enum):
    """Кто пишет боту."""

    OWNER = "owner"
    ADMIN = "admin"
    BUYER = "buyer"


class RoleResolver:
    """Сначала OWNER_IDS, потом таблица admins. Остальные — покупатели."""

    @staticmethod
    async def role_of(session: AsyncSession, user_id: int) -> Role:
        if settings.is_owner(user_id):
            return Role.OWNER
        if await AdminRepository(session).exists(user_id):
            return Role.ADMIN
        return Role.BUYER


class IsOwner(BaseFilter):
    """Пропускает только владельца. Сессию берёт из данных middleware."""

    async def __call__(self, event: Message | CallbackQuery, session: AsyncSession) -> bool:
        if event.from_user is None:
            return False
        role = await RoleResolver.role_of(session, event.from_user.id)
        return role is Role.OWNER


class IsStaff(BaseFilter):
    """Пропускает владельца и админа из таблицы. Сессию берёт из данных middleware."""

    async def __call__(self, event: Message | CallbackQuery, session: AsyncSession) -> bool:
        if event.from_user is None:
            return False
        role = await RoleResolver.role_of(session, event.from_user.id)
        return role in {Role.OWNER, Role.ADMIN}


def admin_only(router: Router) -> Router:
    """Сообщения и кнопки роутера видят владелец и админы. Чужие апдейты идут дальше по роутерам."""
    is_staff = IsStaff()
    router.message.filter(is_staff)
    router.callback_query.filter(is_staff)
    return router
