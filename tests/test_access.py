import pytest

from config import settings
from repositories.admins import AdminRepository
from utils.access import Role, RoleResolver

pytestmark = pytest.mark.asyncio

OWNER_ID = 91001
ADMIN_ID = 91002
BUYER_ID = 91003


async def test_role_of_owner(shop_session, monkeypatch):
    monkeypatch.setattr(settings, "owner_ids", [OWNER_ID])
    # Строка в admins не должна перебивать владельца: сначала смотрим OWNER_IDS.
    await AdminRepository(shop_session).add(OWNER_ID, "Владелец", None, None)

    role = await RoleResolver.role_of(shop_session, OWNER_ID)

    assert role is Role.OWNER


async def test_role_of_admin(shop_session, monkeypatch):
    monkeypatch.setattr(settings, "owner_ids", [OWNER_ID])
    await AdminRepository(shop_session).add(ADMIN_ID, "Админ", "admin", OWNER_ID)

    role = await RoleResolver.role_of(shop_session, ADMIN_ID)

    assert role is Role.ADMIN


async def test_role_of_buyer(shop_session, monkeypatch):
    monkeypatch.setattr(settings, "owner_ids", [OWNER_ID])

    role = await RoleResolver.role_of(shop_session, BUYER_ID)

    assert role is Role.BUYER
