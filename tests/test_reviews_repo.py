from datetime import datetime, timezone

import pytest

from repositories.reviews import ReviewRepository

pytestmark = pytest.mark.asyncio

OLDEST = datetime(2026, 1, 1, 9, 0, tzinfo=timezone.utc)
SAME = datetime(2026, 6, 1, 9, 0, tzinfo=timezone.utc)
NEWER = datetime(2026, 9, 1, 9, 0, tzinfo=timezone.utc)
REJECTED_AT = datetime(2026, 11, 1, 9, 0, tzinfo=timezone.utc)
PENDING_AT = datetime(2026, 12, 1, 9, 0, tzinfo=timezone.utc)


async def test_create_review_stores_photos_in_order(shop_session):
    repo = ReviewRepository(shop_session)

    review = await repo.create_review(
        101,
        "Максим",
        5,
        "Клюшка как новая",
        ["photo-a", "photo-b", "photo-c"],
    )

    assert review.user_id == 101
    assert review.author_name == "Максим"
    assert review.rating == 5
    assert review.text == "Клюшка как новая"
    assert review.status == "pending"
    assert review.moderated_at is None
    assert review.moderated_by is None
    assert [(photo.position, photo.file_id) for photo in review.photos] == [
        (0, "photo-a"),
        (1, "photo-b"),
        (2, "photo-c"),
    ]

    review_id = review.id
    shop_session.expire_all()
    loaded = await repo.get_by_id(review_id)
    assert loaded is not None
    assert loaded.status == "pending"
    assert [(photo.position, photo.file_id) for photo in loaded.photos] == [
        (0, "photo-a"),
        (1, "photo-b"),
        (2, "photo-c"),
    ]
    assert await repo.get_by_id(99999) is None


async def test_has_pending_is_true_only_while_pending(shop_session):
    repo = ReviewRepository(shop_session)
    assert await repo.has_pending(101) is False

    first = await repo.create_review(101, "Максим", 4, "Жду модерацию", [])
    assert await repo.has_pending(101) is True
    assert await repo.has_pending(202) is False

    approved = await repo.moderate(first.id, "approved", 7)
    assert approved is not None
    assert await repo.has_pending(101) is False

    second = await repo.create_review(101, "Максим", 3, "Второй", ["shot"])
    other = await repo.create_review(202, "Пётр", 5, "Чужой", [])
    assert await repo.has_pending(101) is True
    assert await repo.has_pending(202) is True

    rejected = await repo.moderate(second.id, "rejected", 8)
    assert rejected is not None
    assert await repo.has_pending(101) is False
    assert await repo.has_pending(202) is True
    assert other.status == "pending"


async def test_approved_pages_are_newest_first(shop_session):
    repo = ReviewRepository(shop_session)

    pending = await repo.create_review(1, "Аня", 5, "ещё ждёт", ["wait"])
    rejected = await repo.create_review(2, "Борис", 2, "не публикуем", ["no"])
    older = await repo.create_review(3, "Вера", 5, "старый", ["old-a", "old-b"])
    tie_low = await repo.create_review(4, "Глеб", 4, "та же дата, меньший id", [])
    tie_high = await repo.create_review(5, "Дина", 4, "та же дата, больший id", ["tie"])
    newest = await repo.create_review(6, "Егор", 5, "свежий", ["new"])

    pending.created_at = PENDING_AT
    rejected.created_at = REJECTED_AT
    older.created_at = OLDEST
    tie_low.created_at = SAME
    tie_high.created_at = SAME
    newest.created_at = NEWER
    await shop_session.flush()

    assert await repo.moderate(rejected.id, "rejected", 9) is not None
    assert await repo.moderate(older.id, "approved", 9) is not None
    assert await repo.moderate(tie_low.id, "approved", 9) is not None
    assert await repo.moderate(tie_high.id, "approved", 9) is not None
    assert await repo.moderate(newest.id, "approved", 9) is not None

    assert await repo.count_approved() == 4
    assert await repo.has_pending(1) is True

    first = await repo.get_approved_by_offset(0)
    second = await repo.get_approved_by_offset(1)
    third = await repo.get_approved_by_offset(2)
    fourth = await repo.get_approved_by_offset(3)
    assert first is not None and first.id == newest.id
    assert [photo.file_id for photo in first.photos] == ["new"]
    assert second is not None and second.id == tie_high.id
    assert [photo.file_id for photo in second.photos] == ["tie"]
    assert third is not None and third.id == tie_low.id
    assert third.photos == []
    assert fourth is not None and fourth.id == older.id
    assert [(photo.position, photo.file_id) for photo in fourth.photos] == [
        (0, "old-a"),
        (1, "old-b"),
    ]
    assert await repo.get_approved_by_offset(4) is None

    published = {first.id, second.id, third.id, fourth.id}
    assert pending.id not in published
    assert rejected.id not in published


async def test_moderate_approve_and_reject_only_once(shop_session):
    repo = ReviewRepository(shop_session)
    review = await repo.create_review(11, "Иван", 5, "Ок", ["f1", "f2"])

    approved = await repo.moderate(review.id, "approved", 77)
    assert approved is not None
    assert approved.id == review.id
    assert approved.status == "approved"
    assert approved.moderated_by == 77
    assert approved.moderated_at is not None
    assert [(photo.position, photo.file_id) for photo in approved.photos] == [
        (0, "f1"),
        (1, "f2"),
    ]

    assert await repo.moderate(review.id, "rejected", 88) is None
    stored = await repo.get_by_id(review.id)
    assert stored is not None
    assert stored.status == "approved"
    assert stored.moderated_by == 77

    other = await repo.create_review(12, "Пётр", 1, "Плохо", [])
    rejected = await repo.moderate(other.id, "rejected", 77)
    assert rejected is not None
    assert rejected.status == "rejected"
    assert rejected.moderated_by == 77
    assert rejected.moderated_at is not None
    assert rejected.photos == []

    assert await repo.moderate(other.id, "approved", 3) is None
    kept = await repo.get_by_id(other.id)
    assert kept is not None
    assert kept.status == "rejected"
    assert kept.moderated_by == 77

    assert await repo.moderate(99999, "approved", 1) is None
    with pytest.raises(ValueError):
        await repo.moderate(other.id, "pending", 1)
    with pytest.raises(ValueError):
        await repo.moderate(99999, "published", 1)
    assert kept.status == "rejected"
