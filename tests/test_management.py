"""v1.0.3 client list, deletions, blacklist persistence, silent strangers."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import date

import pytest

from botapp.store import Store

OWNER = 888888
CLIENT = 111111
OTHER = 222222


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / "test.sqlite")


def test_clients_and_advertisement_views(store):
    sid1 = store.create_service(CLIENT, "广告甲", 1000, "USDT", "2027-01-20")
    sid2 = store.create_service(CLIENT, "广告乙", 2000, "USDT", "2027-02-20")
    unbound = store.create_invite("@futureclient", "待绑定广告", 3000, "2027-03-20")
    rows = store.clients()
    assert len(rows) == 2
    assert store.get_client(CLIENT)["service_count"] == 2
    assert {a["id"] for a in store.services(client_id=CLIENT)} == {sid1, sid2}
    pending = [r for r in rows if r["telegram_id"] < 0]
    assert len(pending) == 1 and pending[0]["service_count"] == 1
    assert store.get_client(pending[0]["telegram_id"])["display_name"] == "@futureclient"
    assert len(store.pending_invites()) == 1


def test_blacklist_blocks_binding_and_reminders(store):
    sid = store.create_service(CLIENT, "测试广告", 1100, "USDT", "2027-01-20")
    store.mark_started(CLIENT)
    assert store.has_client_access(CLIENT)
    assert [rec for _, rec, _ in store.due_reminders(date(2027, 1, 18), OWNER)] == [OWNER, CLIENT]
    store.set_blocked(CLIENT, True, owner_id=OWNER)
    assert store.is_blocked(CLIENT)
    assert not store.has_client_access(CLIENT)
    assert not store.mark_started(CLIENT)
    assert [rec for _, rec, _ in store.due_reminders(date(2027, 1, 18), OWNER)] == [OWNER]
    token = store.create_invite("测试客户", "新广告", 1200, "2027-02-20")
    assert store.redeem_invite(token, CLIENT, display_name="测试客户")[0] == "blocked"
    assert len(store.blocked_list()) == 1
    store.set_blocked(CLIENT, False, owner_id=OWNER)
    assert not store.is_blocked(CLIENT)
    assert store.redeem_invite(token, CLIENT, display_name="测试客户")[0] == "bound"
    assert len(store.services(client_id=CLIENT)) == 2
    assert store.get_service(sid)


def test_owner_and_unknown_id_cannot_be_blacklisted(store):
    store.create_service(CLIENT, "广告", 100, "USDT", "2027-01-01")
    with pytest.raises(ValueError):
        store.set_blocked(OWNER, True, owner_id=OWNER)
    with pytest.raises(ValueError):
        store.set_blocked(OTHER, True, owner_id=OWNER)
    assert store.blocked_list() == []


def test_service_delete_double_confirmation_idempotence_and_invite_revocation(store):
    token = store.create_invite("待绑定客户", "待绑定广告", 100, "2027-01-20")
    pending = store.services()[0]
    sid = pending["id"]
    assert len(store.clients()) == 1
    intent = store.new_deletion_intent("service", sid)
    outcome = store.confirm_deletion(intent)
    assert outcome == ("applied", "service", sid, 1)
    assert store.confirm_deletion(intent)[0] == "already"
    assert store.get_service(sid) is None
    assert store.clients() == []
    assert store.pending_invites() == []
    assert store.redeem_invite(token, CLIENT, display_name="客户端")[0] == "invalid"
    with store.connect() as db:
        for table in ("events", "renewal_intents", "reminders"):
            assert db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []


def test_client_delete_cascades_ads_and_history_but_keeps_blacklist(store):
    a=store.create_service(CLIENT, "广告A", 100, "USDT", "2027-01-20")
    b=store.create_service(CLIENT, "广告B", 200, "USDT", "2027-01-21")
    c=store.create_service(OTHER, "其他客户", 300, "USDT", "2027-01-22")
    store.set_blocked(CLIENT, True, owner_id=OWNER)
    token=store.new_deletion_intent("client", CLIENT)
    assert store.confirm_deletion(token) == ("applied", "client", CLIENT, 2)
    assert store.get_service(a) is None and store.get_service(b) is None
    assert store.get_service(c) is not None
    assert store.get_client(CLIENT) is None
    assert store.is_blocked(CLIENT)
    assert store.confirm_deletion(token)[0] == "already"
    store2=Store(store.filename)
    assert store2.is_blocked(CLIENT)
    assert not store2.has_client_access(CLIENT)
    with store2.connect() as db:
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []


def test_stale_and_cancelled_delete_does_not_change_data(store):
    sid = store.create_service(CLIENT, "广告", 100, "USDT", "2027-01-20")
    token = store.new_deletion_intent("service", sid)
    assert store.cancel_deletion(token)
    assert store.confirm_deletion(token)[0] == "missing"
    token2 = store.new_deletion_intent("service", sid)
    store.edit_service(sid, "amount_minor", 150)
    assert store.confirm_deletion(token2)[0] == "stale"
    assert store.get_service(sid)["amount_minor"] == 150
    client_token = store.new_deletion_intent("client", CLIENT)
    store.create_service(CLIENT, "新增广告", 100, "USDT", "2027-02-20")
    assert store.confirm_deletion(client_token)[0] == "stale"
    assert len(store.services(client_id=CLIENT)) == 2
    with store.connect() as db:
        db.execute("UPDATE deletion_intents SET created_at='2020-01-01T00:00:00+00:00' WHERE token=?",
                   (store.new_deletion_intent("service", sid),))


def test_concurrent_delete_exactly_once(store):
    sid=store.create_service(CLIENT, "广告", 100, "USDT", "2027-01-20")
    token=store.new_deletion_intent("service", sid)
    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes=list(pool.map(store.confirm_deletion, (token,token)))
    assert sorted(x[0] for x in outcomes)==["already","applied"]
    assert store.get_service(sid) is None


def test_no_data_created_by_unknown_without_binding(store):
    assert not store.has_client_access(OTHER)
    assert store.clients() == []
    assert not store.is_blocked(OTHER)


def test_add_ad_to_existing_bound_client_without_rebinding(store):
    token = store.create_invite("@testclient", "广告A", 1000, "2027-01-20")
    assert store.bound_clients() == []  # Pending invite must not be selectable.
    assert store.redeem_invite(token, CLIENT, username="testclient")[0] == "bound"
    assert len(store.bound_clients()) == 1
    existing_id = store.services(client_id=CLIENT)[0]["id"]
    sid = store.add_ad_for_bound_client(CLIENT, "广告B", 2250, "2027-03-20")
    ads = store.services(client_id=CLIENT)
    assert {row["id"] for row in ads} == {existing_id, sid}
    assert store.get_service(sid)["amount_minor"] == 2250
    assert store.get_service(sid)["currency"] == "USDT"
    assert len(store.pending_invites()) == 0  # No second binding link.
    assert [e["event_type"] for e in store.history(sid)] == ["created"]
    assert store.get_client(CLIENT)["service_count"] == 2
    assert [r["id"] for r in store.services(client_id=OTHER)] == []
    assert store.has_client_access(CLIENT)
    assert store.get_service(existing_id)["expires_on"] == "2027-01-20"


def test_add_ad_rejects_unknown_unbound_and_blacklisted(store):
    token = store.create_invite("新客", "广告A", 1000, "2027-01-20")
    pending_id = store.services()[0]["client_id"]
    for cid in (pending_id, CLIENT, OTHER):
        with pytest.raises(ValueError):
            store.add_ad_for_bound_client(cid, "新广告", 100, "2027-01-20")
    assert store.redeem_invite(token, CLIENT, display_name="客户")[0] == "bound"
    store.set_blocked(CLIENT, True, owner_id=OWNER)
    assert store.bound_clients() == []
    with pytest.raises(ValueError, match="已被拉黑"):
        store.add_ad_for_bound_client(CLIENT, "新广告", 100, "2027-01-20")
    store.set_blocked(CLIENT, False, owner_id=OWNER)
    with pytest.raises(ValueError):
        store.add_ad_for_bound_client(CLIENT, "", 100, "2027-01-20")
    with pytest.raises(ValueError):
        store.add_ad_for_bound_client(CLIENT, "广告B", -1, "2027-01-20")
    with pytest.raises(ValueError):
        store.add_ad_for_bound_client(CLIENT, "广告B", 100, "not-a-date")
    assert len(store.services(client_id=CLIENT)) == 1


def test_bound_client_selection_sql_pagination_and_deletion(store):
    # Several preexisting customers can share multiple ads but appear once.
    for i in range(12):
        cid = 400000 + i
        store.create_service(cid, f"广告{i}", 100, "USDT", "2027-01-20")
        store.mark_started(cid, f"客户{i:02d}")
    store.create_service(800000, "未激活客户", 100, "USDT", "2027-01-20")
    store.set_blocked(400004, True, owner_id=OWNER)
    first = store.bound_clients(offset=0, limit=8)
    second = store.bound_clients(offset=8, limit=8)
    eligible = first + second
    assert len(eligible) == 11
    assert len({c["telegram_id"] for c in eligible}) == 11
    assert all(c["telegram_id"] not in (800000, 400004) for c in eligible)
    selected = eligible[0]["telegram_id"]
    sid = store.add_ad_for_bound_client(selected, "另一广告", 750, "2027-02-02")
    assert store.get_client(selected)["service_count"] == 2
    assert store.get_service(sid)["client_id"] == selected
    token = store.new_deletion_intent("client", selected)
    assert store.confirm_deletion(token)[0] == "applied"
    with pytest.raises(ValueError):
        store.add_ad_for_bound_client(selected, "删除后不能加入", 100, "2027-01-20")
