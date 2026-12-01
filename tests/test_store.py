from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta

import pytest

from botapp.store import Store, parse_amount, parse_date, money


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / "contracts.sqlite")


def test_amounts_and_dates():
    assert parse_amount("10.25 USDT") == (1025, "USDT")
    assert parse_amount("10.25") == (1025, "USDT")
    assert money(1025, "USDT") == "10.25 USDT"
    for bad in ["1.001 USDT", "-1 USDT", "NaN USDT", "1 HKD", "3.50 A1"]:
        with pytest.raises(ValueError):
            parse_amount(bad)
    assert parse_date("2026-12-31") == "2026-12-31"
    with pytest.raises(ValueError):
        parse_date("2026-02-30")


def test_create_view_and_client_scope(store):
    sid = store.create_service(111111, "甲频道广告", 1200, "USDT", "2026-12-31")
    store.create_service(222222, "乙频道广告", 400, "USDT", "2026-12-02")
    assert store.get_service(sid)["client_id"] == 111111
    assert len(store.services(client_id=111111)) == 1
    assert store.services(client_id=333333) == []
    assert store.history(sid, client_id=222222) == []
    assert store.mark_started(333333) is False
    assert store.mark_started(111111, "甲客户") is True
    assert len(store.history(sid, client_id=111111)) == 1


def test_renew_idempotent_and_dates(store):
    sid = store.create_service(111111, "广告A", 2000, "USDT", "2026-12-31")
    token = store.new_intent(sid, 30)
    result, s = store.confirm_renewal(token, date(2026, 12, 1))
    assert result == "applied"
    assert s["expires_on"] == "2027-01-30"
    again, _ = store.confirm_renewal(token, date(2026, 12, 1))
    assert again == "already"
    assert len([e for e in store.history(sid) if e["event_type"] == "renewed"]) == 1
    token2 = store.new_intent(sid, 7)
    assert store.edit_service(sid, "expires_on", "2027-01-31")
    assert store.confirm_renewal(token2, date(2026, 12, 2))[0] == "stale"
    token3 = store.new_intent(sid, 7)
    assert store.confirm_renewal(token3, date(2027, 2, 4))[1]["expires_on"] == "2027-02-11"


def test_concurrent_renew_same_token(store):
    sid = store.create_service(111111, "广告", 900, "USDT", "2027-01-01")
    token = store.new_intent(sid, 30)
    with ThreadPoolExecutor(max_workers=2) as pool:
        replies = list(pool.map(lambda _: store.confirm_renewal(token, date(2026, 12, 1))[0], range(2)))
    assert sorted(replies) == ["already", "applied"]
    assert store.get_service(sid)["expires_on"] == "2027-01-31"
    assert len([e for e in store.history(sid) if e["event_type"] == "renewed"]) == 1


def test_reminder_claim_per_recipient_per_expiry(store):
    sid = store.create_service(111111, "广告", 100, "USDT", "2026-12-31")
    due = store.due_reminders(date(2026, 12, 29), 999999)
    assert len(due) == 1 and due[0][1:] == (999999, "d2")
    assert store.mark_started(111111)
    assert len(store.due_reminders(date(2026, 12, 29), 999999)) == 2
    assert store.due_reminders(date(2026, 12, 30), 999999) == []
    assert store.claim_reminder_stage(sid, 999999, "2026-12-31", 0, "d2")
    assert not store.claim_reminder_stage(sid, 999999, "2026-12-31", 0, "d2")
    store.complete_reminder_stage(sid, 999999, "2026-12-31", 0, "d2", "sent")
    assert store.reminder_stage_statuses()[0]["status"] == "sent"
    assert store.claim_reminder_stage(sid, 999999, "2026-12-31", 0, "d0")
    store.edit_service(sid, "amount_minor", 200)
    assert not store.claim_reminder_stage(sid, 999999, "2026-12-31", 0, "d2")
    store.edit_service(sid, "expires_on", "2027-01-01")
    assert store.claim_reminder_stage(sid, 999999, "2027-01-01", 1, "d2")


def test_sqlite_integrity(store):
    with store.connect() as db:
        assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert db.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        assert db.execute("PRAGMA foreign_keys").fetchone()[0] == 1


def test_client_started_before_owner_add(store):
    assert store.mark_started(222222, "先启动") is False
    sid = store.create_service(222222, "后绑定", 500, "USDT", "2026-12-31")
    recipients = store.due_reminders(date(2026, 12, 29), 999999)
    assert any(recipient == 222222 and svc["id"] == sid for svc, recipient, stage in recipients)


def test_unknown_delivery_recovery(tmp_path):
    path = tmp_path / "db.sqlite"
    store = Store(path)
    sid = store.create_service(555555, "示例", 100, "USDT", "2026-12-31")
    assert store.claim_reminder_stage(sid, 999999, "2026-12-31", 0, "d2")
    store2 = Store(path)  # restart
    statuses = store2.reminder_stage_statuses()
    assert statuses[0]["status"] == "unknown"
    assert not store2.claim_reminder_stage(sid, 999999, "2026-12-31", 0, "d2")


def test_poll_cursor_persistence(store):
    assert store.polling_offset() is None
    store.save_polling_offset(12345)
    assert store.polling_offset() == 12345
    store.save_polling_offset(12344)
    assert store.polling_offset() == 12345
    with pytest.raises(ValueError):
        store.save_polling_offset(0)


def test_distinct_intents_and_expiration(store):
    sid = store.create_service(111111, "合成广告", 2000, "USDT", "2026-12-31")
    expired = store.new_intent(sid, 7)
    with store.connect() as db:
        db.execute("UPDATE renewal_intents SET created_at='2020-01-01T00:00:00+00:00' WHERE token=?", (expired,))
    assert store.confirm_renewal(expired, date(2026, 12, 1))[0] == "stale"
    options = [store.new_intent(sid, days) for days in (7, 30)]
    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(lambda token: store.confirm_renewal(token, date(2026, 12, 1))[0], options))
    assert sorted(outcomes) == ["applied", "stale"]
    assert [e["event_type"] for e in store.history(sid)].count("renewed") == 1


def test_idle_cursor_can_accept_a_new_update_id_sequence(store):
    store.save_polling_offset(900000)
    with store.connect() as db:
        db.execute("UPDATE runtime_state SET value='2020-01-01T00:00:00+00:00' WHERE key='next_offset_at'")
    assert store.polling_offset() is None
    store.save_polling_offset(300)
    assert store.polling_offset() == 300


def test_invite_username_and_self_binding_flow(store):
    token = store.create_invite("@testclient", "甲频道广告", 1234, "2026-12-31")
    pending = store.services()
    assert len(pending) == 1 and pending[0]["client_id"] < 0
    # Owner reminders work before customer activates the link.
    assert [uid for _, uid, _ in store.due_reminders(date(2026, 12, 29), 888888)] == [888888]
    assert store.redeem_invite(token, 111111, username="other")[0] == "mismatch"
    assert store.redeem_invite(token, 111111, username="TestClient")[0] == "bound"
    assert store.redeem_invite(token, 111111, username="TestClient")[0] == "already"
    assert store.redeem_invite(token, 222222, username="TestClient")[0] == "used"
    s = store.services(client_id=111111)
    assert len(s) == 1 and s[0]["currency"] == "USDT"
    assert store.services(client_id=222222) == []
    assert [uid for _, uid, _ in store.due_reminders(date(2026, 12, 29), 888888)] == [888888, 111111]


def test_invite_with_remark_and_transactional_renewal(store):
    token = store.create_invite("没有用户名的客户", "广告", 2500, "2026-12-31")
    sid = store.services()[0]["id"]
    intent = store.new_intent(sid, 30)
    assert store.confirm_renewal(intent, date(2026, 12, 1))[0] == "applied"
    assert store.redeem_invite(token, 333333, display_name="实际用户")[0] == "bound"
    assert store.get_service(sid)["expires_on"] == "2027-01-30"
    assert store.get_service(sid)["client_id"] == 333333
    assert [e["event_type"] for e in store.history(sid)].count("renewed") == 1
