"""Requires aiogram; exercises the actual async private-message delivery worker."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

pytest.importorskip("aiogram")

from botapp.announcements import send_one_announcement
from botapp.store import Store

OWNER, ALLOWED, BLOCKED = 678888, 611111, 622222


class FakeBot:
    def __init__(self, raises: Exception | None = None):
        self.sent = []
        self.raises = raises

    async def send_message(self, *, chat_id: int, text: str):
        self.sent.append((chat_id, text))
        if self.raises:
            raise self.raises
        return SimpleNamespace(message_id=202)


def setup(tmp_path):
    store = Store(tmp_path / "announce.sqlite")
    for cid in (ALLOWED, BLOCKED):
        store.create_service(cid, "测试", 1000, "USDT", "2028-01-01")
        store.mark_started(cid)
    token = store.announcement_draft("公告")
    assert store.announcement_confirm(token, OWNER) == ("active", 2)
    store.set_blocked(BLOCKED, True, owner_id=OWNER)
    return store, token


def test_worker_sends_once_and_skips_blocked(tmp_path):
    store, token = setup(tmp_path)
    bot = FakeBot()

    async def scenario():
        a = await send_one_announcement(bot, store, OWNER)
        b = await send_one_announcement(bot, store, OWNER)
        c = await send_one_announcement(bot, store, OWNER)
        return a, b, c

    assert asyncio.run(scenario()) == ("sent", "skipped", "idle")
    assert bot.sent == [(ALLOWED, "📢 频道主公告\n\n公告")]
    status = store.announcement_status(token)
    assert status["sent"] == 1 and status["skipped"] == 1
    assert status["status"] == "completed"


def test_network_failure_not_retried(tmp_path):
    store, token = setup(tmp_path)
    bot = FakeBot(TimeoutError("Telegram may have received it"))
    assert asyncio.run(send_one_announcement(bot, store, OWNER)) == "unknown"
    store = Store(store.filename)
    assert store.announcement_status(token)["unknown"] == 1
    assert asyncio.run(send_one_announcement(FakeBot(), store, OWNER)) == "skipped"
    assert asyncio.run(send_one_announcement(FakeBot(), store, OWNER)) == "idle"
    assert store.announcement_status(token)["status"] == "completed"
