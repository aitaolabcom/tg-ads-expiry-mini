"""v1.0.4: bound-client one-shot announcement and at-most-once protection."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import pytest

from botapp.store import Store

OWNER = 888888
CLIENT1, CLIENT2, CLIENT3, UNSTARTED, STRANGER = 111111, 222222, 333333, 444444, 555555


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "test.sqlite")
    for cid in (CLIENT1, CLIENT2, CLIENT3, UNSTARTED, OWNER):
        s.create_service(cid, "合成广告", 1000, "USDT", "2027-12-31")
    for cid in (CLIENT1, CLIENT2, CLIENT3, OWNER):
        s.mark_started(cid)
    s.create_service(CLIENT1, "另一广告", 2000, "USDT", "2027-12-31")
    return s


def test_announcement_snapshot_only_bound_started_unblocked_distinct(store):
    store.set_blocked(CLIENT3, True, owner_id=OWNER)
    assert store.announcement_recipient_count(OWNER) == 2
    token = store.announcement_draft("测试公告\n请查看您的广告服务")
    assert store.announcement_confirm(token, OWNER) == ("active", 2)
    assert store.announcement_confirm(token, OWNER) == ("active", 2)
    assert store.announcement_status(token)["total"] == 2
    sent = []
    for _ in range(2):
        item = store.announcement_claim_next()
        assert item is not None
        assert item[1] in (CLIENT1, CLIENT2)
        assert item[1] not in sent
        sent.append(item[1])
        assert item[2] == "测试公告\n请查看您的广告服务"
        assert store.announcement_recipient_allowed(item[1], OWNER)
        assert store.announcement_complete(item[0], item[1], "sent", 123)
        assert not store.announcement_complete(item[0], item[1], "sent", 124)
    assert store.announcement_claim_next() is None
    summary = store.announcement_status(token)
    assert summary["status"] == "completed" and summary["sent"] == 2
    assert store.latest_announcement()["token"] == token


def test_duplicate_concurrent_confirmation(store):
    token = store.announcement_draft("公告")
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: store.announcement_confirm(token, OWNER), range(2)))
    assert results == [("active", 3), ("active", 3)]
    assert store.announcement_status(token)["total"] == 3


def test_only_one_campaign_and_cancel_draft_and_active(store):
    a = store.announcement_draft("第一条")
    b = store.announcement_draft("第二条")
    assert store.announcement_confirm(a, OWNER) == ("active", 3)
    assert store.announcement_confirm(b, OWNER) == ("busy", 0)
    assert store.announcement_cancel(a) == "active"  # stale preview cancel does not stop it
    assert store.announcement_cancel(a, allow_active=True) == "cancelled"
    assert store.announcement_cancel(a, allow_active=True) == "cancelled"
    assert store.announcement_claim_next() is None
    assert store.announcement_status(a)["skipped"] == 3
    assert store.announcement_confirm(b, OWNER) == ("active", 3)
    assert store.announcement_cancel(b, allow_active=True) == "cancelled"
    c = store.announcement_draft("草稿取消")
    assert store.announcement_cancel(c) == "cancelled"
    assert store.announcement_confirm(c, OWNER)[0] == "cancelled"


def test_blocked_or_deleted_after_snapshot_skipped_and_not_retried(store):
    token = store.announcement_draft("重要通知")
    assert store.announcement_confirm(token, OWNER) == ("active", 3)
    store.set_blocked(CLIENT1, True, owner_id=OWNER)
    assert not store.announcement_recipient_allowed(CLIENT1, OWNER)
    intent = store.new_deletion_intent("client", CLIENT2)
    assert store.confirm_deletion(intent)[0] == "applied"
    for _ in range(3):
        row = store.announcement_claim_next()
        assert row
        status = "sent" if store.announcement_recipient_allowed(row[1], OWNER) else "skipped"
        assert store.announcement_complete(row[0], row[1], status)
    assert store.announcement_claim_next() is None
    summary = store.announcement_status(token)
    assert summary["sent"] == 1 and summary["skipped"] == 2
    assert summary["status"] == "completed"


def test_restart_preserves_progress_and_marks_inflight_unknown(store):
    token = store.announcement_draft("公告需要续发")
    store.announcement_confirm(token, OWNER)
    first = store.announcement_claim_next()
    assert first
    again = Store(store.filename)
    status = again.announcement_status(token)
    assert status["unknown"] == 1 and status["pending"] == 2
    recipients = set()
    while True:
        item = again.announcement_claim_next()
        if item is None:
            break
        recipients.add(item[1])
        assert item[1] != first[1]
        again.announcement_complete(item[0], item[1], "sent")
    assert len(recipients) == 2
    assert again.announcement_status(token)["status"] == "completed"


def test_announcement_zero_recipients_expiry_length_validation(tmp_path):
    store = Store(tmp_path / "test.sqlite")
    for bad in ("", "  ", "a" * 2001):
        with pytest.raises(ValueError):
            store.announcement_draft(bad)
    t = store.announcement_draft("公告")
    assert store.announcement_confirm(t, OWNER) == ("empty", 0)
    assert store.announcement_status(t)["status"] == "cancelled"
    t2 = store.announcement_draft("即将过期")
    with store.connect() as db:
        db.execute("UPDATE announcements SET created_at=? WHERE token=?",
                   ((datetime.now(timezone.utc) - timedelta(minutes=20)).isoformat(), t2))
    assert store.announcement_confirm(t2, OWNER) == ("expired", 0)


def test_announcement_no_channel_data_and_sqlite_integrity(store):
    token = store.announcement_draft("测试")
    assert store.announcement_confirm(token, OWNER) == ("active", 3)
    with store.connect() as db:
        assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        ids = [row[0] for row in db.execute("SELECT recipient_id FROM announcement_deliveries")]
        assert all(i > 0 and i != OWNER for i in ids)
