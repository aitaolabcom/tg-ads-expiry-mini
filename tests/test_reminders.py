"""Reminder schedule / opt-out regression (Beijing time, per-cycle idempotence)."""
import asyncio
from datetime import date, datetime
from zoneinfo import ZoneInfo

from botapp.reminders import send_due_reminders
from botapp.store import Store


class FakeBot:
    def __init__(self, fail=False):
        self.sent = []
        self.fail = fail

    async def send_message(self, *, chat_id, text, **kwargs):
        if self.fail:
            raise TimeoutError("unknown delivery")
        self.sent.append((chat_id, text, kwargs))


def stamp(year, month, day, hour=9):
    return datetime(year, month, day, hour, tzinfo=ZoneInfo("Asia/Shanghai"))


def test_two_stage_messages_and_no_duplicates(tmp_path):
    store = Store(tmp_path / "db.sqlite")
    sid = store.create_service(111111, "广告甲", 1800, "USDT", "2026-12-31")
    store.mark_started(111111)
    bot = FakeBot()
    assert asyncio.run(send_due_reminders(bot, store, 999999, now=stamp(2026, 12, 28))) == 0
    assert asyncio.run(send_due_reminders(bot, store, 999999, now=stamp(2026, 12, 29, 8))) == 0
    assert asyncio.run(send_due_reminders(bot, store, 999999, now=stamp(2026, 12, 29))) == 2
    assert asyncio.run(send_due_reminders(bot, store, 999999, now=stamp(2026, 12, 29))) == 0
    assert asyncio.run(send_due_reminders(bot, store, 999999, now=stamp(2026, 12, 30))) == 0
    assert asyncio.run(send_due_reminders(bot, store, 999999, now=stamp(2026, 12, 31))) == 2
    assert asyncio.run(send_due_reminders(bot, store, 999999, now=stamp(2027, 1, 1))) == 0
    assert [x[0] for x in bot.sent] == [999999, 111111, 999999, 111111]
    assert "提前2天" in bot.sent[1][1]
    assert "请尽快续费，避免广告有效期过期" in bot.sent[3][1]
    reminder_buttons = bot.sent[1][2]["reply_markup"].inline_keyboard
    assert reminder_buttons[0][0].text == "💬 联系频道主续费"
    assert reminder_buttons[1][0].callback_data == f"nr:{sid}:0"
    assert "reply_markup" not in bot.sent[0][2]
    statuses = store.reminder_stage_statuses()
    assert len(statuses) == 4
    assert {r["stage"] for r in statuses} == {"d2", "d0"}
    assert all(r["status"] == "sent" for r in statuses)


def test_customer_declines_and_both_reminders_suppressed(tmp_path):
    store = Store(tmp_path / "db.sqlite")
    sid = store.create_service(111111, "广告甲", 1800, "USDT", "2026-12-31")
    other = store.create_service(111111, "广告乙", 1000, "USDT", "2026-12-31")
    store.mark_started(111111)
    bot = FakeBot()
    assert asyncio.run(send_due_reminders(bot, store, 999999, now=stamp(2026, 12, 29))) == 4
    assert store.decline_renewal(sid, 111111, 0) == "declined"
    assert store.decline_renewal(sid, 111111, 0) == "already"
    assert store.is_renewal_declined(sid, 0)
    assert asyncio.run(send_due_reminders(bot, store, 999999, now=stamp(2026, 12, 31))) == 2
    assert all(s["service_id"] != sid or s["stage"] == "d2" for s in store.reminder_stage_statuses())
    assert len([e for e in store.history(sid) if e["event_type"] == "no_renew"]) == 1
    assert not store.is_renewal_declined(other, 0)


def test_stale_button_cannot_decline_new_cycle(tmp_path):
    store = Store(tmp_path / "db.sqlite")
    sid = store.create_service(111111, "广告", 1000, "USDT", "2026-12-31")
    store.mark_started(111111)
    assert store.decline_renewal(sid, 222222, 0) == "forbidden"
    assert store.decline_renewal(sid, 111111, 0) == "declined"
    token = store.new_intent(sid, 30)
    assert store.confirm_renewal(token, date(2026, 12, 1))[0] == "applied"
    assert store.decline_renewal(sid, 111111, 0) == "stale"
    assert not store.is_renewal_declined(sid, 1)
    assert store.decline_renewal(sid, 111111, 1) == "declined"
    store.edit_service(sid, "expires_on", "2027-03-01")
    assert not store.is_renewal_declined(sid, 2)


def test_reminders_unknown_not_retried(tmp_path):
    store = Store(tmp_path / "db.sqlite")
    store.create_service(111111, "广告", 1800, "USDT", "2026-12-31")
    bot = FakeBot(fail=True)
    assert asyncio.run(send_due_reminders(bot, store, 999999, now=stamp(2026, 12, 29))) == 0
    assert len(store.reminder_stage_statuses()) == 1  # Only owner; customer not started
    assert store.reminder_stage_statuses()[0]["status"] == "unknown"
    assert asyncio.run(send_due_reminders(FakeBot(), store, 999999, now=stamp(2026, 12, 29))) == 0


def test_blacklist_and_deleted_services(tmp_path):
    store = Store(tmp_path / "db.sqlite")
    sid = store.create_service(111111, "广告", 1800, "USDT", "2026-12-31")
    store.mark_started(111111)
    store.set_blocked(111111, True, owner_id=999999)
    assert store.decline_renewal(sid, 111111, 0) == "forbidden"
    b = FakeBot()
    assert asyncio.run(send_due_reminders(b, store, 999999, now=stamp(2026, 12, 29))) == 1
    assert [x[0] for x in b.sent] == [999999]
    # Existing old reminder records survive migration; new table is independent.
    with store.connect() as db:
        db.execute("INSERT INTO reminders VALUES(?,?,?,?,?,?,?)",
                   (sid,999999,"2026-12-31",0,"sent","t","t"))
    assert len(store.reminder_statuses()) == 1
    token = store.new_deletion_intent("service", sid)
    assert store.confirm_deletion(token)[0] == "applied"
    assert store.reminder_stage_statuses() == []
    assert store.reminder_statuses() == []


def test_migration_existing_db_and_claim_after_optout(tmp_path):
    path = tmp_path / "db.sqlite"
    store = Store(path)
    sid = store.create_service(111111, "广告", 1800, "USDT", "2026-12-31")
    store.mark_started(111111)
    with store.connect() as db:
        db.execute("INSERT INTO reminders VALUES(?,?,?,?,?,?,?)",
                   (sid,999999,"2026-12-31",0,"sent","t","t"))
    store = Store(path)  # migration must preserve old records
    assert len(store.reminder_statuses()) == 1
    assert store.decline_renewal(sid, 111111, 0) == "declined"
    assert not store.claim_reminder_stage(sid, 999999, "2026-12-31", 0, "d0")
    assert not store.claim_reminder_stage(sid, 111111, "2026-12-31", 0, "d2")


def test_reminders_only_at_beijing_day_boundary(tmp_path):
    store = Store(tmp_path / "db.sqlite")
    store.create_service(111111, "广告", 1800, "USDT", "2026-12-31")
    bot = FakeBot()
    # 00:59 UTC on 29th is 08:59 Beijing, too early.
    utc = datetime(2026, 12, 29, 0, 59, tzinfo=ZoneInfo("UTC"))
    assert asyncio.run(send_due_reminders(bot, store, 999999, now=utc)) == 0
    assert asyncio.run(send_due_reminders(bot, store, 999999, now=stamp(2026, 12, 29))) == 1
