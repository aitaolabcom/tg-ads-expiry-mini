import asyncio
from datetime import date
from itertools import count

from aiogram import Bot
from aiogram.client.session.base import BaseSession
import pytest
from aiogram.exceptions import TelegramBadRequest, TelegramConflictError, TelegramNetworkError
from aiogram.methods import GetUpdates
from aiogram.types import Update

from botapp.store import Store
from botapp.telegram_bot import make_dispatcher

OWNER, CLIENT, OTHER = 12345, 23456, 34567
BOT = 45678


class Wire(BaseSession):
    def __init__(self):
        super().__init__()
        self.calls = []
        self.expire_ack = False

    async def make_request(self, bot, method, timeout=None):
        self.calls.append(method)
        await asyncio.sleep(0)
        if method.__api_method__ == "getMe":
            from aiogram.types import User
            return User(id=BOT, is_bot=True, first_name="Example", username="example_reminder_bot")
        if self.expire_ack and method.__api_method__ == "answerCallbackQuery":
            raise TelegramBadRequest(method=method, message="query is too old and response timeout expired")
        return True

    async def close(self):
        pass

    async def stream_content(self, *args, **kwargs):
        raise AssertionError("Unexpected download")
        yield  # Implement the async generator interface.


class Trial:
    def __init__(self, tmp_path):
        self.store = Store(tmp_path / "mini.sqlite")
        self.dispatcher = make_dispatcher(self.store, OWNER)
        self.wire = Wire()
        self.bot = Bot(str(BOT) + ":" + "synthetic".ljust(35, "_"), session=self.wire)
        self.ids = count(1)

    @staticmethod
    def user(uid, bot=False):
        return {"id": uid, "is_bot": bot, "first_name": "Test", "username": "testclient" if uid == CLIENT else None}

    def message(self, uid, text, chat=None, kind="private"):
        number = next(self.ids)
        return Update.model_validate({"update_id": number, "message": {
            "message_id": number, "date": 1795850000, "text": text,
            "chat": {"id": uid if chat is None else chat, "type": kind}, "from": self.user(uid),
        }})

    def callback(self, uid, data, chat=None, kind="private"):
        number = next(self.ids)
        return Update.model_validate({"update_id": number, "callback_query": {
            "id": str(number), "from": self.user(uid), "chat_instance": "test-chat", "data": data,
            "message": {"message_id": 42, "date": 1795850000, "chat": {
                "id": uid if chat is None else chat, "type": kind}, "from": self.user(BOT, True)},
        }})

    async def send(self, event):
        await self.dispatcher.feed_update(self.bot, event)

    @property
    def last(self):
        return self.wire.calls[-1]

    def buttons(self):
        return [button.callback_data for row in self.last.reply_markup.inline_keyboard for button in row]


def test_owner_add_fsm_and_customer_read_only_history(tmp_path):
    t = Trial(tmp_path)

    async def scenario():
        await t.send(t.message(CLIENT, "/start"))
        assert t.wire.calls == []  # Unknown customer gets absolutely no reply.
        assert t.store.clients() == []  # No stranger record is created.
        await t.send(t.message(OWNER, "/start"))
        assert t.buttons() == ["o:add", "o:addad", "o:clients:0", "o:ads:0", "o:due", "o:announcement", "o:settings"]
        await t.send(t.callback(OWNER, "o:add"))
        assert "第1/4步" in t.last.text
        await t.send(t.message(OWNER, "@x"))
        assert "格式不正确" in t.last.text
        for text in ("@testclient", "合成广告", "80", "2026-12-31"):
            await t.send(t.message(OWNER, text))
        row, = t.store.services()
        assert row["client_id"] < 0 and row["amount_minor"] == 8000
        token = t.store.pending_invites()[0]["token"]
        await t.send(t.message(CLIENT, "/start " + token))
        assert "已绑定" in t.last.text
        assert t.store.get_service(row["id"])["client_id"] == CLIENT
        await t.send(t.callback(OWNER, "o:clients:0"))
        assert t.buttons()[0].startswith("cl:")
        await t.send(t.callback(OWNER, "o:ads:0"))
        assert t.buttons()[0] == f"s:{row['id']}"
        await t.send(t.callback(OWNER, t.buttons()[0]))
        assert f"r:{row['id']}" in t.buttons()
        assert f"del:s:{row['id']}" in t.buttons()
        await t.send(t.message(CLIENT, "/start"))
        assert t.buttons() == ["c:list:0", "c:history:0"]
        await t.send(t.callback(CLIENT, "c:list:0"))
        await t.send(t.callback(CLIENT, t.buttons()[0]))
        assert "北京时间" in t.last.text and "80.00" not in t.last.text
        assert t.buttons()[0] == f"ch:{row['id']}"
        await t.send(t.callback(CLIENT, t.buttons()[0]))
        assert "创建服务" in t.last.text

    asyncio.run(scenario())


def test_fast_fsm_input_and_rapid_navigation(tmp_path):
    t = Trial(tmp_path)

    async def scenario():
        await t.send(t.callback(OWNER, "o:add"))
        updates = [t.message(OWNER, value) for value in (str(CLIENT), "测试", "2", "2026-12-31", "2026-12-31")]
        await asyncio.gather(*(t.send(update) for update in updates))
        assert len(t.store.pending_invites()) == 1
        offset = len(t.wire.calls)
        await asyncio.gather(*(t.send(t.callback(OWNER, "o:home" if i % 2 else "o:ads:0")) for i in range(32)))
        methods = [call.__api_method__ for call in t.wire.calls[offset:]]
        assert methods == ["answerCallbackQuery", "editMessageText"] * 32
        assert "续费管理" in t.last.text

    asyncio.run(scenario())


def test_duplicate_tokens_expired_ack_and_stale_edit(tmp_path):
    t = Trial(tmp_path)
    sid = t.store.create_service(CLIENT, "合成广告", 300, "USDT", "2099-01-01")

    async def scenario():
        await t.send(t.callback(OWNER, f"p:{sid}:custom"))
        await t.send(t.message(OWNER, "99999"))
        assert "1—3660" in t.last.text
        await t.send(t.message(OWNER, "12"))
        first = t.buttons()[0]
        await t.send(t.callback(OWNER, f"p:{sid}:30"))
        second = t.buttons()[0]
        await t.send(t.callback(OWNER, f"ed:{sid}"))
        t.wire.expire_ack = True
        first_update = t.callback(OWNER, first)
        await asyncio.gather(t.send(first_update), t.send(first_update), t.send(t.callback(OWNER, second)))
        assert t.store.get_service(sid)["expires_on"] == "2099-01-13"
        assert [e["event_type"] for e in t.store.history(sid)].count("renewed") == 1
        t.wire.expire_ack = False
        await t.send(t.callback(OWNER, f"ed:{sid}"))
        token = t.store.new_intent(sid, 7)
        t.store.confirm_renewal(token, date(2026, 12, 1))
        await t.send(t.message(OWNER, "2099-01-02"))
        assert "已更新" in t.last.text
        assert t.store.get_service(sid)["expires_on"] == "2099-01-20"

    asyncio.run(scenario())


def test_cancel_invalidates_confirmation_and_isolates_accounts(tmp_path):
    t = Trial(tmp_path)
    sid = t.store.create_service(CLIENT, "秘密甲", 120, "USDT", "2099-01-01")
    t.store.create_service(OTHER, "秘密乙", 500, "USDT", "2099-01-01")

    async def scenario():
        await t.send(t.callback(OWNER, f"p:{sid}:7"))
        accept, cancel = t.buttons()
        await t.send(t.callback(CLIENT, accept))
        assert t.last.text == "无权限"
        await t.send(t.callback(OTHER, f"ch:{sid}"))
        assert "无权限" in t.last.text and "秘密甲" not in t.last.text
        await t.send(t.callback(CLIENT, "c:list:0"))
        assert t.buttons() == [f"s:{sid}", "c:home"]
        for event in [t.callback(OWNER, accept, chat=CLIENT),
                      t.callback(OWNER, accept, chat=-100111, kind="channel"),
                      t.message(OWNER, "/start", chat=-100111, kind="supergroup")]:
            total = len(t.wire.calls)
            await t.send(event)
            assert len(t.wire.calls) == total
        await t.send(t.callback(OWNER, cancel))
        assert "已取消" in t.last.text
        await t.send(t.callback(OWNER, accept))
        assert "确认链接无效" in t.last.text and t.store.get_service(sid)["cycle"] == 0

    asyncio.run(scenario())


def test_poll_conflict_and_repeated_update_cursor(tmp_path):
    from botapp.main import private_polling
    t = Trial(tmp_path)
    t.store.save_polling_offset(2)
    update1, update2, update3 = (t.message(OWNER, "/start") for _ in range(3))

    class Poll:
        async def get_updates(self, **options):
            offsets.append(options["offset"])
            if len(offsets) == 1:
                return [update3, update2, update2, update1]
            raise TelegramConflictError(method=GetUpdates(), message="conflict")

    offsets, processed = [], []

    class Handler:
        async def feed_update(self, bot, update):
            processed.append(update.update_id)
            if update == update2:
                raise TelegramNetworkError(method=GetUpdates(), message="reply response lost")

    async def scenario():
        ready = asyncio.Event()
        with pytest.raises(RuntimeError, match="409"):
            await private_polling(Poll(), Handler(), t.store, ready)
        assert ready.is_set()
        assert offsets == [2, 4] and processed == [2, 3]
        assert t.store.polling_offset() == 4
        ready.clear()
        with pytest.raises(RuntimeError, match="409"):
            await private_polling(Poll(), Handler(), t.store, ready)
        assert not ready.is_set()

    asyncio.run(scenario())


def test_main_offline_stops_before_constructing_bot(monkeypatch):
    from botapp import main as runtime

    def forbidden():
        pytest.fail("configuration read before offline gate")

    monkeypatch.setenv("ALLOW_LIVE", "NO")
    monkeypatch.setattr(runtime, "configuration", forbidden)
    with pytest.raises(RuntimeError, match="安全门禁"):
        asyncio.run(runtime.main())


def test_preflight_rejects_webhook(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from botapp import main as runtime
    calls = []

    class MockBot:
        id = BOT
        def __init__(self, token):
            self.session = self
        async def get_webhook_info(self):
            calls.append("getWebhookInfo")
            return SimpleNamespace(url="https://example.invalid/webhook", pending_update_count=0)
        async def get_me(self):
            calls.append("getMe")
            return SimpleNamespace(id=BOT, is_bot=True, username="test")
        async def close(self):
            calls.append("close")

    monkeypatch.setenv("ALLOW_LIVE", "YES")
    monkeypatch.setattr(runtime, "Bot", MockBot)
    monkeypatch.setattr(runtime, "configuration", lambda: ("fixture", OWNER, tmp_path / "mini.sqlite"))
    with pytest.raises(RuntimeError, match="Webhook"):
        asyncio.run(runtime.main())
    assert calls == ["getWebhookInfo", "getMe", "close"]


def test_strangers_blocked_customers_and_deletion_ui(tmp_path):
    t = Trial(tmp_path)
    sid = t.store.create_service(CLIENT, "广告A", 1500, "USDT", "2027-01-01")

    async def scenario():
        # Unregistered person receives nothing, not even an /id lookup.
        for event in (t.message(OTHER, "/start"), t.message(OTHER, "/id"),
                      t.message(OTHER, "找频道主"), t.callback(OTHER, "c:home")):
            count = len(t.wire.calls)
            await t.send(event)
            assert len(t.wire.calls) == count
        assert t.store.clients()[0]["telegram_id"] == CLIENT

        await t.send(t.callback(OWNER, "o:clients:0"))
        assert t.buttons()[0] == f"cl:{CLIENT}"
        await t.send(t.callback(OWNER, f"cl:{CLIENT}"))
        assert f"bl:{CLIENT}" in t.buttons()
        await t.send(t.callback(OWNER, f"bl:{CLIENT}"))
        assert t.store.is_blocked(CLIENT)
        for event in (t.message(CLIENT, "/start"), t.message(CLIENT, "/id"),
                      t.callback(CLIENT, "c:list:0")):
            count = len(t.wire.calls)
            await t.send(event)
            assert len(t.wire.calls) == count
        await t.send(t.callback(OWNER, f"ub:{CLIENT}"))
        assert not t.store.is_blocked(CLIENT)
        await t.send(t.message(CLIENT, "/start"))
        assert t.buttons() == ["c:list:0", "c:history:0"]

        await t.send(t.callback(OWNER, f"del:s:{sid}"))
        confirm, cancel = t.buttons()
        await t.send(t.callback(OWNER, cancel))
        assert t.store.get_service(sid) is not None
        await t.send(t.callback(OWNER, confirm))
        assert t.store.get_service(sid) is not None
        await t.send(t.callback(OWNER, f"del:s:{sid}"))
        confirm, cancel = t.buttons()
        await t.send(t.callback(OWNER, confirm))
        assert t.store.get_service(sid) is None
        await t.send(t.callback(OWNER, confirm))
        assert t.store.get_service(sid) is None
        prev = len(t.wire.calls)
        await t.send(t.message(CLIENT, "/start"))
        # After deletion the former customer becomes unknown and gets no reply.
        assert len(t.wire.calls) == prev

    asyncio.run(scenario())


def test_announcement_owner_only_preview_confirm_and_duplicate(tmp_path):
    t = Trial(tmp_path)
    t.store.create_service(CLIENT, "合成广告", 1000, "USDT", "2027-01-20")
    t.store.mark_started(CLIENT)

    async def scenario():
        await t.send(t.callback(OTHER, "o:announcement"))
        assert t.wire.calls == []  # Completely unknown accounts remain silent.
        await t.send(t.callback(CLIENT, "o:announcement"))
        assert t.last.text == "无权限"  # Legitimate clients cannot broadcast.
        await t.send(t.callback(OWNER, "o:announcement"))
        assert "发送一次性" in t.last.text
        await t.send(t.message(OWNER, "今晚22点维护广告服务查询"))
        assert "公告预览" in t.last.text
        yes, no = t.buttons()
        await t.send(t.callback(CLIENT, yes))
        assert t.last.text == "无权限"
        await t.send(t.callback(OWNER, yes))
        assert "发送中" in t.last.text
        await t.send(t.callback(OWNER, yes))
        assert "发送中" in t.last.text
        assert t.store.announcement_status(yes.split(":")[-1])["total"] == 1
        assert t.store.announcement_status(yes.split(":")[-1])["pending"] == 1

    asyncio.run(scenario())


def test_client_no_renew_button_per_service_and_old_cycle(tmp_path):
    t = Trial(tmp_path)
    sid = t.store.create_service(CLIENT, "广告甲", 1000, "USDT", "2026-12-31")
    other_sid = t.store.create_service(CLIENT, "广告乙", 2000, "USDT", "2026-12-31")
    t.store.mark_started(CLIENT)

    async def scenario():
        await t.send(t.callback(OTHER, f"nr:{sid}:0"))
        assert not t.store.is_renewal_declined(sid, 0)
        await t.send(t.callback(OWNER, f"nr:{sid}:0"))
        assert not t.store.is_renewal_declined(sid, 0)
        await t.send(t.callback(CLIENT, f"nr:{sid}:0"))
        assert t.store.is_renewal_declined(sid, 0)
        assert "不再续费" in t.last.text
        await t.send(t.callback(CLIENT, f"nr:{sid}:0"))
        assert [e["event_type"] for e in t.store.history(sid)].count("no_renew") == 1
        assert not t.store.is_renewal_declined(other_sid, 0)
        token = t.store.new_intent(sid, 30)
        assert t.store.confirm_renewal(token, date(2026, 12, 1))[0] == "applied"
        await t.send(t.callback(CLIENT, f"nr:{sid}:0"))
        assert not t.store.is_renewal_declined(sid, 1)
        await t.send(t.callback(OWNER, f"s:{sid}"))
        assert "不再续费" not in t.last.text

    asyncio.run(scenario())


def test_owner_add_ad_to_existing_client_no_new_invite(tmp_path):
    t = Trial(tmp_path)
    token = t.store.create_invite("@testclient", "首条广告", 1200, "2027-01-10")

    async def scenario():
        await t.send(t.message(CLIENT, "/start " + token))
        assert t.store.get_client(CLIENT)["service_count"] == 1
        await t.send(t.callback(OWNER, "o:addad"))
        assert "选择已绑定客户" in t.last.text
        assert f"aa:pick:{CLIENT}" in t.buttons()
        await t.send(t.callback(OWNER, f"aa:pick:{CLIENT}"))
        assert "第1/3步" in t.last.text
        for value in ("第二条广告", "27.50", "2027-02-15"):
            await t.send(t.message(OWNER, value))
        assert "已新增广告" in t.last.text
        rows = t.store.services(client_id=CLIENT)
        assert len(rows) == 2
        assert rows[1]["amount_minor"] == 2750
        assert t.store.pending_invites() == []
        await t.send(t.callback(CLIENT, "c:list:0"))
        ids = [x for x in t.buttons() if x.startswith("s:")]
        assert set(ids) == {f"s:{r['id']}" for r in rows}
        before = len(t.wire.calls)
        await t.send(t.callback(OTHER, "o:addad"))
        assert len(t.wire.calls) == before  # Stranger is silent.

    asyncio.run(scenario())


def test_add_ad_rechecks_client_status_after_selection(tmp_path):
    t = Trial(tmp_path)
    t.store.create_service(CLIENT, "第一条", 100, "USDT", "2027-01-10")
    t.store.mark_started(CLIENT)

    async def scenario():
        await t.send(t.callback(OWNER, f"aa:pick:{CLIENT}"))
        assert "第1/3步" in t.last.text
        await t.send(t.message(OWNER, "第二条"))
        await t.send(t.message(OWNER, "4"))
        t.store.set_blocked(CLIENT, True, owner_id=OWNER)
        await t.send(t.message(OWNER, "2027-02-20"))
        assert "无法新增广告" in t.last.text
        assert len(t.store.services(client_id=CLIENT)) == 1

    asyncio.run(scenario())


def test_owner_contact_settings_via_telegram_and_stranger_silence(tmp_path):
    t=Trial(tmp_path)
    async def scenario():
        await t.send(t.message(OTHER, '/start'))
        assert not t.wire.calls
        await t.send(t.message(OWNER, '/start'))
        assert 'o:settings' in t.buttons()
        await t.send(t.callback(OWNER, 'o:settings'))
        assert '续费联系方式' in t.last.text
        await t.send(t.callback(OWNER, 'contact:edit'))
        assert '用户名' in t.last.text
        await t.send(t.message(OWNER,'@a'))
        assert '格式不正确' in t.last.text
        await t.send(t.message(OWNER,'@OwnerReal_321'))
        assert '已保存' in t.last.text
        assert t.store.owner_contact_username() == 'OwnerReal_321'
        await t.send(t.callback(OWNER,'contact:id'))
        assert t.store.owner_contact_username() == ''
        await t.send(t.callback(OWNER,'contact:me'))
        assert t.store.owner_contact_username() == ''  # test owner has no username; preserved
        at=len(t.wire.calls)
        await t.send(t.message(OTHER,'random message'))
        await t.send(t.callback(OTHER, 'o:settings'))
        assert len(t.wire.calls) == at
    asyncio.run(scenario())
