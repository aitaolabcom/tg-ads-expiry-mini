"""v1.0.7 reminder button regression. Run with aiogram dependencies installed."""
import asyncio
from datetime import datetime
from zoneinfo import ZoneInfo

from botapp.reminders import owner_contact_url, send_due_reminders
from botapp.store import Store


class Bot:
    def __init__(self):
        self.sent = []

    async def send_message(self, *, chat_id, text, **kwargs):
        self.sent.append((chat_id, text, kwargs))


def beijing(day):
    return datetime.fromisoformat(f"{day}T09:00:00").replace(tzinfo=ZoneInfo("Asia/Shanghai"))


def test_contact_and_decline_in_both_reminders(tmp_path, monkeypatch):
    monkeypatch.setenv("OWNER_CONTACT_USERNAME", "ContactAdmin123")
    store = Store(tmp_path / "bot.sqlite")
    sid = store.create_service(111111, "测试广告", 1800, "USDT", "2026-12-31")
    store.mark_started(111111)
    bot = Bot()
    for day in ("2026-12-29", "2026-12-31"):
        assert asyncio.run(send_due_reminders(bot, store, 999999, now=beijing(day))) == 2
        assert asyncio.run(send_due_reminders(bot, store, 999999, now=beijing(day))) == 0
    assert len(bot.sent) == 4
    for owner, customer in ((bot.sent[0], bot.sent[1]), (bot.sent[2], bot.sent[3])):
        assert "reply_markup" not in owner[2]
        rows = customer[2]["reply_markup"].inline_keyboard
        assert len(rows) == 2
        assert rows[0][0].text == "💬 联系频道主续费"
        assert rows[0][0].url == "https://t.me/ContactAdmin123"
        assert rows[0][0].callback_data is None
        assert rows[1][0].text == "🚫 不再续费"
        assert rows[1][0].callback_data == f"nr:{sid}:0"
    assert "请尽快续费，避免广告有效期过期" in bot.sent[3][1]


def test_contact_fallback_and_invalid_env(monkeypatch):
    monkeypatch.delenv("OWNER_CONTACT_USERNAME", raising=False)
    assert owner_contact_url(999999) == "tg://user?id=999999"
    monkeypatch.setenv("OWNER_CONTACT_USERNAME", "@ContactAdmin123")
    assert owner_contact_url(999999) == "https://t.me/ContactAdmin123"
    monkeypatch.setenv("OWNER_CONTACT_USERNAME", "https://t.me/wrong")
    assert owner_contact_url(999999) == "tg://user?id=999999"


def test_decline_still_stops_followup(tmp_path, monkeypatch):
    monkeypatch.delenv("OWNER_CONTACT_USERNAME", raising=False)
    store = Store(tmp_path / "bot.sqlite")
    sid = store.create_service(111111, "测试广告", 1800, "USDT", "2026-12-31")
    store.mark_started(111111)
    bot = Bot()
    assert asyncio.run(send_due_reminders(bot, store, 999999, now=beijing("2026-12-29"))) == 2
    assert store.decline_renewal(sid, 111111, 0) == "declined"
    assert asyncio.run(send_due_reminders(bot, store, 999999, now=beijing("2026-12-31"))) == 0
    assert len(bot.sent) == 2
