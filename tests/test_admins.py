import pytest

from repositories.admins import AdminRepository

pytestmark = pytest.mark.asyncio


async def test_add_admin_then_exists(shop_session):
    repo = AdminRepository(shop_session)

    already = await repo.add(101, "Максим", "maxim", 1)

    assert already is False
    assert await repo.exists(101) is True
    assert await repo.ids() == [101]
    admins = await repo.list()
    assert len(admins) == 1
    assert admins[0].telegram_id == 101
    assert admins[0].name == "Максим"
    assert admins[0].username == "maxim"
    assert admins[0].added_by == 1


async def test_add_duplicate_keeps_one_row(shop_session):
    repo = AdminRepository(shop_session)
    await repo.add(101, "Максим", "maxim", 1)

    already = await repo.add(101, "Другое имя", "other", 2)

    assert already is True
    admins = await repo.list()
    assert len(admins) == 1
    assert admins[0].name == "Максим"
    assert admins[0].username == "maxim"
    assert admins[0].added_by == 1


async def test_remove_admin(shop_session):
    repo = AdminRepository(shop_session)
    await repo.add(101, "Максим", None, None)
    await repo.add(102, "Второй", None, 1)

    removed = await repo.remove(101)

    assert removed is True
    assert await repo.exists(101) is False
    assert await repo.ids() == [102]
    assert await repo.remove(999) is False


async def test_bootstrap_on_empty_table(shop_session):
    repo = AdminRepository(shop_session)

    await repo.bootstrap([201, 201, 202])

    assert await repo.ids() == [201, 202]
    admins = await repo.list()
    assert [admin.name for admin in admins] == ["201", "202"]
    assert all(admin.username is None and admin.added_by is None for admin in admins)


async def test_bootstrap_on_nonempty_table_changes_nothing(shop_session):
    repo = AdminRepository(shop_session)
    await repo.add(201, "Уже в таблице", "kept", 7)

    await repo.bootstrap([201, 202, 303])

    admins = await repo.list()
    assert len(admins) == 1
    assert admins[0].telegram_id == 201
    assert admins[0].name == "Уже в таблице"
    assert admins[0].username == "kept"
    assert admins[0].added_by == 7
    assert await repo.exists(202) is False
    assert await repo.exists(303) is False
