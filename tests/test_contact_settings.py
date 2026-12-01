"""No-live-contact-settings tests. aiogram required for full dispatch tests."""
import asyncio
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest
from botapp.reminders import (normalize_contact_username, configured_contact_username,
                              owner_contact_url, send_due_reminders)
from botapp.store import Store


def test_persistent_contact_override(tmp_path, monkeypatch):
    monkeypatch.setenv("OWNER_CONTACT_USERNAME", "OldEnvContact")
    db = tmp_path / "bot.sqlite"
    s = Store(db)
    assert owner_contact_url(999999, s) == "https://t.me/OldEnvContact"
    s.set_owner_contact_username("NewOwnerName")
    assert owner_contact_url(999999, s) == "https://t.me/NewOwnerName"
    assert owner_contact_url(999999, Store(db)) == "https://t.me/NewOwnerName"
    s.set_owner_contact_username("")
    assert owner_contact_url(999999, Store(db)) == "tg://user?id=999999"
    assert configured_contact_username(Store(db)) == ""


@pytest.mark.parametrize("raw,expected", [
    ("@Owner_123", "Owner_123"),
    ("Owner_123", "Owner_123"),
    ("https://t.me/Owner_123", "Owner_123"),
    (" https://T.ME/Owner_123 ", "Owner_123"),
])
def test_contact_format(raw, expected):
    assert normalize_contact_username(raw) == expected


@pytest.mark.parametrize("raw", ["", "@a", "123abc", "https://t.me/bad/path",
                                  "https://evil.com/owner123", "@username?x", "加群", "http://t.me/Owner_123"])
def test_reject_non_contact(raw):
    with pytest.raises(ValueError):
        normalize_contact_username(raw)


def test_db_validation(tmp_path):
    store=Store(tmp_path / "b.sqlite")
    for value in ("@Owner_123", "https://t.me/Owner_123", "a", "111111", "emoji😀"):
        with pytest.raises(ValueError):
            store.set_owner_contact_username(value)


class MockBot:
    def __init__(self): self.sent=[]
    async def send_message(self, *, chat_id, text, **kwargs):
        self.sent.append((chat_id, text, kwargs))


def test_reminder_uses_updated_contact_without_restart(tmp_path, monkeypatch):
    monkeypatch.delenv("OWNER_CONTACT_USERNAME", raising=False)
    store=Store(tmp_path / "b.sqlite")
    store.mark_started(111111)
    bot=MockBot()
    store.set_owner_contact_username("OwnerBefore")
    store.create_service(111111, "AD1", 1000, "USDT", "2026-12-10")
    store.create_service(111111, "AD2", 2000, "USDT", "2026-12-12")
    utc8=ZoneInfo("Asia/Shanghai")
    def day(d): return datetime.fromisoformat(d+"T09:00:00").replace(tzinfo=utc8)
    assert asyncio.run(send_due_reminders(bot,store,999999,now=day("2026-12-08"))) == 2
    customer_msgs=[m for m in bot.sent if m[0]==111111]
    assert customer_msgs[0][2]["reply_markup"].inline_keyboard[0][0].url=="https://t.me/OwnerBefore"
    store.set_owner_contact_username("OwnerAfter")
    assert asyncio.run(send_due_reminders(bot,store,999999,now=day("2026-12-10"))) >= 2
    customer_msgs=[m for m in bot.sent if m[0]==111111]
    assert customer_msgs[-1][2]["reply_markup"].inline_keyboard[0][0].url=="https://t.me/OwnerAfter"
