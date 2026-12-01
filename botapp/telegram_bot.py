"""Small Chinese-language Telegram UI; ONLY private chats, no channel methods."""
from __future__ import annotations

import logging
import re
from datetime import date, datetime
from zoneinfo import ZoneInfo

from aiogram import Dispatcher, F, Router
from aiogram.enums import ChatType
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import SimpleEventIsolation
from aiogram.types import CallbackQuery, InaccessibleMessage, InlineKeyboardButton, InlineKeyboardMarkup, Message

from .store import Store, money, parse_amount, parse_date
from .reminders import configured_contact_username, normalize_contact_username, owner_contact_url

log = logging.getLogger(__name__)
ZONE = ZoneInfo("Asia/Shanghai")


def today() -> date:
    from datetime import datetime
    return datetime.now(ZONE).date()


def keyboard(*rows: tuple[str, str]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=title, callback_data=cb)] for title, cb in rows
    ])


class Add(StatesGroup):
    client = State()
    label = State()
    price = State()
    expiry = State()


class AddAd(StatesGroup):
    label = State()
    price = State()
    expiry = State()


class Edit(StatesGroup):
    value = State()


class CustomPeriod(StatesGroup):
    days = State()


class Announcement(StatesGroup):
    text = State()


class ContactSetting(StatesGroup):
    username = State()


def service_description(s: dict) -> str:
    return (f"📄 {s['label']}（#{s['id']}）\n"
            f"客户：{s.get('display_name') or '已绑定用户'}\n"
            f"价格：{money(s['amount_minor'], 'USDT')}\n"
            f"到期：{s['expires_on']}（北京时间）")


async def show(callback: CallbackQuery, text: str, kb: InlineKeyboardMarkup | None = None) -> None:
    """ACK is done by caller BEFORE this potentially slow network edit."""
    msg = callback.message
    if msg is None:
        return
    if isinstance(msg, InaccessibleMessage):
        await callback.bot.send_message(chat_id=msg.chat.id, text=text, reply_markup=kb)
        return
    try:
        await callback.bot.edit_message_text(
            text=text, chat_id=msg.chat.id, message_id=msg.message_id,
            reply_markup=kb)
    except TelegramBadRequest as exc:
        reason = exc.message.lower()
        if "message is not modified" in reason:
            return
        if "message to edit not found" not in reason and "message can't be edited" not in reason:
            raise
        await callback.bot.send_message(chat_id=msg.chat.id, text=text, reply_markup=kb)


async def acknowledge(cb: CallbackQuery, text: str | None = None) -> None:
    try:
        await cb.answer(text)
    except TelegramBadRequest as exc:
        if "query is too old" not in exc.message.lower() and "query id is invalid" not in exc.message.lower():
            raise
        log.info("Callback acknowledgement expired")


def private_message(msg: Message) -> bool:
    return (msg.chat.type == ChatType.PRIVATE and msg.from_user is not None
            and not msg.from_user.is_bot and msg.chat.id == msg.from_user.id > 0)


def private_callback(cb: CallbackQuery) -> bool:
    return (cb.message is not None and cb.message.chat.type == ChatType.PRIVATE
            and not cb.from_user.is_bot and cb.message.chat.id == cb.from_user.id > 0
            and (cb.data is None or len(cb.data.encode("utf-8")) <= 64))


def make_dispatcher(store: Store, owner_id: int) -> Dispatcher:
    dp = Dispatcher(events_isolation=SimpleEventIsolation())
    router = Router()
    def owner(user_id: int) -> bool:
        return user_id == owner_id

    def permitted_message(msg: Message) -> bool:
        if not private_message(msg):
            return False
        user_id = msg.from_user.id
        if owner(user_id):
            return True
        if store.is_blocked(user_id):
            return False
        if store.has_client_access(user_id):
            return True
        # An unbound client can ONLY submit a deep link sent by the owner.
        # Invalid links are silently ignored; strangers never receive a response.
        return bool(re.fullmatch(r"/start(?:@[A-Za-z0-9_]+)?\s+b_[A-Za-z0-9_-]{10,80}",
                                 (msg.text or "").strip()))

    def permitted_callback(cb: CallbackQuery) -> bool:
        return (private_callback(cb) and
                (owner(cb.from_user.id) or store.has_client_access(cb.from_user.id)))

    router.message.filter(permitted_message)
    router.callback_query.filter(permitted_callback)

    def owner_menu():
        return keyboard(("➕ 新增客户", "o:add"), ("➕ 新增广告", "o:addad"),
                        ("👥 客户列表", "o:clients:0"), ("📋 广告列表", "o:ads:0"),
                        ("⏰ 即将到期", "o:due"), ("📢 发送公告", "o:announcement"),
                        ("⚙️ 频道主设置", "o:settings"))

    def client_menu():
        return keyboard(("📅 我的广告", "c:list:0"), ("🕘 历史记录", "c:history:0"))

    @router.message(CommandStart())
    async def start(msg: Message, state: FSMContext):
        await state.clear()
        uid = msg.from_user.id if msg.from_user else 0
        if owner(uid):
            await msg.answer("广告到期续费管理\n请选择操作：", reply_markup=owner_menu())
            return
        username = msg.from_user.username or ""
        name = ("@" + username) if username else msg.from_user.full_name
        parts = (msg.text or "").strip().split(maxsplit=1)
        if len(parts) == 2 and parts[1].startswith("b_"):
            result, sid = store.redeem_invite(parts[1].strip(), uid, username=username, display_name=name)
            if result in ("bound", "already"):
                await msg.answer("✅ 已绑定广告服务" if result == "bound" else "✅ 此链接已绑定到你的账号",
                                 reply_markup=client_menu())
            # Invalid/expired/forged links and blocked users receive no response.
        elif store.has_client_access(uid):
            store.mark_started(uid, name)
            await msg.answer("广告服务查询\n请选择操作：", reply_markup=client_menu())
        # Completely unknown users remain silent and are not persisted.

    @router.message(Command("id"))
    async def show_my_id(msg: Message):
        # Owner and existing clients only. Strangers cannot query/reach the bot.
        if owner(msg.from_user.id) or store.has_client_access(msg.from_user.id):
            await msg.answer(f"你的 Telegram 数字 ID：{msg.from_user.id}\n正常绑定广告无需提供此号码，使用频道主发送的专属链接即可。")

    @router.message(Command("cancel"))
    async def cancel(msg: Message, state: FSMContext):
        await state.clear()
        if owner(msg.from_user.id):
            await msg.answer("已取消。", reply_markup=owner_menu())
        elif store.has_client_access(msg.from_user.id):
            await msg.answer("已取消。", reply_markup=client_menu())

    @router.callback_query(F.data.in_({"o:home", "c:home"}))
    async def home(cb: CallbackQuery, state: FSMContext):
        uid = cb.from_user.id
        await acknowledge(cb)
        await state.clear()
        if owner(uid):
            await show(cb, "广告到期续费管理", owner_menu())
        elif store.has_client_access(uid):
            await show(cb, "我的广告服务", client_menu())

    def contact_settings_keyboard():
        return keyboard(("✅ 使用我的 Telegram 账号", "contact:me"),
                        ("✏️ 手动设置联系用户名", "contact:edit"),
                        ("🔗 改用数字 ID 链接（备用）", "contact:id"),
                        ("返回主菜单", "o:home"))

    def contact_settings_text() -> str:
        username = configured_contact_username(store)
        link = owner_contact_url(owner_id, store)
        status = (f"@{username}" if username else "数字 ID 链接（可能受 Telegram 隐私设置限制）")
        return ("⚙️ 频道主设置 · 续费联系方式\n\n"
                f"当前联系账号：{status}\n"
                f"客户点击后的链接：{link}\n\n"
                "这项设置直接保存在机器人数据库中，立即影响今后新发送的提醒。\n"
                "不需要修改 .env、源码或重启容器。\n"
                "仅频道主本人可以更改；客户消息不会由机器人转发给你。")

    @router.callback_query(F.data == "o:settings")
    async def owner_settings(cb: CallbackQuery, state: FSMContext):
        if not owner(cb.from_user.id):
            return
        await acknowledge(cb)
        await state.clear()
        await show(cb, contact_settings_text(), contact_settings_keyboard())

    @router.callback_query(F.data == "contact:me")
    async def contact_use_me(cb: CallbackQuery, state: FSMContext):
        if not owner(cb.from_user.id):
            return
        await acknowledge(cb)
        await state.clear()
        username = cb.from_user.username or ""
        try:
            username = normalize_contact_username(username)
        except ValueError:
            await show(cb, "你的 Telegram 账号没有可用的公开 @用户名。请先在 Telegram 设置公开用户名，或者手动输入正确的续费联系账号。",
                       keyboard(("✏️ 手动设置", "contact:edit"), ("返回设置", "o:settings")))
            return
        store.set_owner_contact_username(username)
        await show(cb, "✅ 已保存本人联系方式。\n\n" + contact_settings_text(), contact_settings_keyboard())

    @router.callback_query(F.data == "contact:edit")
    async def contact_edit(cb: CallbackQuery, state: FSMContext):
        if not owner(cb.from_user.id):
            return
        await acknowledge(cb)
        await state.clear()
        await state.set_state(ContactSetting.username)
        await show(cb, "请输入频道主续费联系账号的公开 Telegram 用户名。\n\n"
                       "示例：@MyTelegramName\n也支持 https://t.me/MyTelegramName\n\n"
                       "注意：填的是你接收客户私聊的账号，不是本机器人、群或频道用户名。\n"
                       "输入 /cancel 取消设置。", keyboard(("取消", "o:settings")))

    @router.message(ContactSetting.username)
    async def contact_input(msg: Message, state: FSMContext):
        if not owner(msg.from_user.id):
            return
        try:
            username = normalize_contact_username(msg.text or "")
        except ValueError as exc:
            await msg.answer(str(exc) + "\n请重新输入，或发送 /cancel 取消。")
            return
        store.set_owner_contact_username(username)
        await state.clear()
        await msg.answer("✅ 续费联系方式已保存。\n\n" + contact_settings_text(),
                         reply_markup=contact_settings_keyboard())

    @router.callback_query(F.data == "contact:id")
    async def contact_use_id(cb: CallbackQuery, state: FSMContext):
        if not owner(cb.from_user.id):
            return
        await acknowledge(cb)
        await state.clear()
        store.set_owner_contact_username("")
        await show(cb, "✅ 已改为数字 ID 链接。注意：Telegram 隐私限制可能导致部分客户无法直接打开个人私聊。\n\n"
                   + contact_settings_text(), contact_settings_keyboard())

    def announcement_text(status: dict) -> str:
        labels = {"draft": "待确认", "active": "发送中", "completed": "已完成", "cancelled": "已停止"}
        return (f"📢 公告状态：{labels.get(status['status'], status['status'])}\n"
                f"目标客户：{status['total']} 位\n"
                f"已发送：{status['sent']}\n"
                f"发送失败：{status['failed']}\n"
                f"结果未知：{status['unknown']}\n"
                f"已跳过：{status['skipped']}\n"
                f"待发送：{status['pending'] + status['sending']}\n\n"
                "网络超时的未知结果不会自动重发，以避免重复公告。")

    def announcement_keyboard(token: str, active: bool):
        rows = [("🔄 刷新进度", f"bc:status:{token}")]
        if active:
            rows.append(("⛔ 停止剩余发送", f"bc:stop:{token}"))
        rows.append(("返回主菜单", "o:home"))
        return keyboard(*rows)

    @router.callback_query(F.data == "o:announcement")
    async def announcement_begin(cb: CallbackQuery, state: FSMContext):
        if not owner(cb.from_user.id):
            await cb.answer("无权限")
            return
        await acknowledge(cb)
        await state.clear()
        latest = store.latest_announcement()
        count = store.announcement_recipient_count(owner_id)
        await state.set_state(Announcement.text)
        kb = keyboard(("查看上次公告", f"bc:status:{latest['token']}"),
                      ("取消", "o:home")) if latest else keyboard(("取消", "o:home"))
        await show(cb, f"📢 发送一次性私聊公告\n当前可发送客户：{count} 位\n\n"
                       "请输入公告正文（1—2000字）。\n"
                       "只发给已绑定、未拉黑的客户，每位一条，不会发到频道。\n"
                       "输入 /cancel 可取消。", kb)

    @router.message(Announcement.text)
    async def announcement_input(msg: Message, state: FSMContext):
        if not owner(msg.from_user.id):
            return
        body = (msg.text or "").strip()
        try:
            token = store.announcement_draft(body)
        except ValueError as exc:
            await msg.answer(str(exc))
            return
        await state.clear()
        count = store.announcement_recipient_count(owner_id)
        await msg.answer(f"📢 公告预览（预计 {count} 位客户）\n\n{body}\n\n"
                         "确认后才会开始发送。发送时如果客户被删除或拉黑将自动跳过。",
                         reply_markup=keyboard(("✅ 确认群发", f"bc:yes:{token}"),
                                               ("取消", f"bc:no:{token}")))

    @router.callback_query(F.data.regexp(r"^bc:(yes|no|status|stop):[0-9a-f]{32}$"))
    async def announcement_actions(cb: CallbackQuery, state: FSMContext):
        if not owner(cb.from_user.id):
            await cb.answer("无权限")
            return
        await acknowledge(cb)
        await state.clear()
        _, action, token = cb.data.split(":", 2)
        if action == "no":
            result = store.announcement_cancel(token)
            await show(cb, "已取消公告草稿。" if result == "cancelled" else
                       "公告已进入发送流程，需在进度页点击停止后续发送。", owner_menu())
            return
        if action == "stop":
            store.announcement_cancel(token, allow_active=True)
        elif action == "yes":
            result, count = store.announcement_confirm(token, owner_id)
            if result != "active":
                error = {"missing": "公告不存在。", "expired": "确认已过期（15分钟）。",
                         "empty": "没有可发送的已绑定客户。", "busy": "另一条公告仍在发送，请稍后。",
                         "completed": "公告已发送完成。", "cancelled": "公告已取消。"}
                if result == "draft":
                    return
                if result not in ("active",):
                    await show(cb, error.get(result, "公告状态已变化。"), owner_menu())
                    return
        status = store.announcement_status(token)
        if status is None:
            await show(cb, "没有找到这条公告。", owner_menu())
        else:
            await show(cb, announcement_text(status),
                       announcement_keyboard(token, status["status"] == "active"))

    @router.callback_query(F.data == "o:addad")
    async def add_ad_begin(cb: CallbackQuery, state: FSMContext):
        if not owner(cb.from_user.id):
            return
        await acknowledge(cb)
        await state.clear()
        await render_add_ad_clients(cb, page=0)

    async def render_add_ad_clients(cb: CallbackQuery, page: int):
        page = min(max(page, 0), 10000)
        rows = store.bound_clients(offset=page * 8, limit=9)
        buttons = [(f"{(c['display_name'] or str(c['telegram_id']))[:24]} · {c['service_count']}条广告",
                    f"aa:pick:{c['telegram_id']}") for c in rows[:8]]
        if page:
            buttons.append(("上一页", f"aa:clients:{page-1}"))
        if len(rows) > 8:
            buttons.append(("下一页", f"aa:clients:{page+1}"))
        buttons.append(("返回主菜单", "o:home"))
        await show(cb,
                   "➕ 新增广告 · 选择已绑定客户\n无需再次添加客户或生成绑定链接。" if rows
                   else "目前没有可选择的已绑定客户，请先使用「新增客户」建立绑定。",
                   keyboard(*buttons))

    @router.callback_query(F.data.regexp(r"^aa:clients:[0-9]{1,5}$"))
    async def add_ad_clients_page(cb: CallbackQuery, state: FSMContext):
        if not owner(cb.from_user.id):
            return
        await acknowledge(cb)
        await state.clear()
        await render_add_ad_clients(cb, int(cb.data.rsplit(":", 1)[1]))

    @router.callback_query(F.data.regexp(r"^aa:pick:[0-9]{1,18}$"))
    async def add_ad_pick(cb: CallbackQuery, state: FSMContext):
        if not owner(cb.from_user.id):
            return
        await acknowledge(cb)
        await state.clear()
        client_id = int(cb.data.rsplit(":", 1)[1])
        # A stale button cannot create an ad for an unknown, pending or blocked user.
        client = store.get_client(client_id)
        if not client or not client["started_at"] or client["blocked"] or client_id <= 0:
            await show(cb, "客户未绑定、已被拉黑或已删除，请重新选择。",
                       keyboard(("返回选择客户", "o:addad")))
            return
        await state.set_state(AddAd.label)
        await state.set_data({"client_id": client_id})
        await show(cb, f"为客户「{client['display_name'] or client_id}」新增广告 · 第1/3步\n"
                       "请输入广告名称（发送 /cancel 取消）。")

    @router.message(AddAd.label)
    async def add_ad_label(msg: Message, state: FSMContext):
        if not owner(msg.from_user.id):
            return
        label = (msg.text or "").strip()
        if not 1 <= len(label) <= 100:
            await msg.answer("广告名称请填1—100个字符")
            return
        await state.update_data(label=label)
        await state.set_state(AddAd.price)
        await msg.answer("第2/3步：请输入广告价格（USDT），例如 10 或 10.50")

    @router.message(AddAd.price)
    async def add_ad_price(msg: Message, state: FSMContext):
        if not owner(msg.from_user.id):
            return
        try:
            cents, _ = parse_amount(msg.text or "")
        except ValueError as exc:
            await msg.answer(str(exc))
            return
        await state.update_data(amount_minor=cents)
        await state.set_state(AddAd.expiry)
        await msg.answer("第3/3步：请输入到期日期 YYYY-MM-DD（北京时间）")

    @router.message(AddAd.expiry)
    async def add_ad_expiry(msg: Message, state: FSMContext):
        if not owner(msg.from_user.id):
            return
        try:
            expiry = parse_date(msg.text or "")
        except ValueError as exc:
            await msg.answer(str(exc))
            return
        info = await state.get_data()
        await state.clear()
        try:
            sid = store.add_ad_for_bound_client(
                info["client_id"], info["label"], info["amount_minor"], expiry)
        except ValueError as exc:
            await msg.answer(f"无法新增广告：{exc}", reply_markup=owner_menu())
            return
        await msg.answer(f"✅ 已新增广告（#{sid}）\n广告：{info['label']}\n"
                         f"价格：{money(info['amount_minor'])}\n到期：{expiry}（北京时间）\n"
                         "该广告已自动归属原客户，无须重新绑定。",
                         reply_markup=keyboard(("查看广告", f"s:{sid}"),
                                               ("继续新增广告", "o:addad"),
                                               ("返回主菜单", "o:home")))

    @router.callback_query(F.data == "o:add")
    async def add_begin(cb: CallbackQuery, state: FSMContext):
        if not owner(cb.from_user.id):
            await cb.answer("无权限", show_alert=True)
            return
        await acknowledge(cb)
        await state.clear()
        await state.set_state(Add.client)
        await show(cb, "新增客户 · 第1/4步\n仅首次登记客户使用。已经绑定的客户请点「新增广告」。\n请输入客户 @用户名或备注名称。\n保存后会生成专属绑定链接。\n\n发送 /cancel 取消")

    @router.message(Add.client)
    async def add_client(msg: Message, state: FSMContext):
        if not owner(msg.from_user.id):
            return
        value = (msg.text or "").strip()
        if not 1 <= len(value) <= 100:
            await msg.answer("请输入1—100字符的 @用户名或客户备注")
            return
        if value.startswith("@"):
            import re
            if not re.fullmatch(r"@[A-Za-z0-9_]{4,32}", value):
                await msg.answer("@用户名格式不正确。没有用户名可直接填写备注，例如『张先生』")
                return
        await state.update_data(client_hint=value)
        await state.set_state(Add.label)
        await msg.answer("第2/4步：请输入广告名称或备注（例如『A频道横幅』）")

    @router.message(Add.label)
    async def add_label(msg: Message, state: FSMContext):
        if not owner(msg.from_user.id):
            return
        label = (msg.text or "").strip()
        if not 1 <= len(label) <= 100:
            await msg.answer("广告名称请填1—100个字符")
            return
        await state.update_data(label=label)
        await state.set_state(Add.price)
        await msg.answer("第3/4步：请输入广告价格（USDT），例如 10 或 10.50")

    @router.message(Add.price)
    async def add_price(msg: Message, state: FSMContext):
        if not owner(msg.from_user.id):
            return
        try:
            cents, currency = parse_amount(msg.text or "")
        except ValueError as exc:
            await msg.answer(str(exc))
            return
        await state.update_data(amount_minor=cents, currency=currency)
        await state.set_state(Add.expiry)
        await msg.answer("第4/4步：请输入到期日期 YYYY-MM-DD（北京时间），例如 2026-12-31")

    @router.message(Add.expiry)
    async def add_expiry(msg: Message, state: FSMContext):
        if not owner(msg.from_user.id):
            return
        try:
            expiry = parse_date(msg.text or "")
        except ValueError as exc:
            await msg.answer(str(exc))
            return
        values = await state.get_data()
        token = store.create_invite(values["client_hint"], values["label"], values["amount_minor"], expiry)
        await state.clear()
        me = await msg.bot.get_me()
        link = f"https://t.me/{me.username}?start={token}" if me.username else f"/start {token}"
        await msg.answer(f"✅ 已登记待绑定广告\n客户：{values['client_hint']}\n广告：{values['label']}\n"
                         f"价格：{money(values['amount_minor'], 'USDT')}\n到期：{expiry}（北京时间）\n\n"
                         f"请将以下专属链接私聊发给客户。客户点击「开始」后即自动绑定，无需提供数字 ID。\n"
                         f"{link}\n\n链接30天有效，请勿公开转发。",
                         reply_markup=owner_menu())

    @router.callback_query(F.data.regexp(r"^o:clients:[0-9]{1,5}$"))
    async def owner_clients(cb: CallbackQuery, state: FSMContext):
        if not owner(cb.from_user.id):
            return
        await acknowledge(cb)
        await state.clear()
        page = min(int(cb.data.rsplit(":", 1)[1]), 10000)
        rows = store.clients(offset=page * 8, limit=9)
        buttons = []
        for c in rows[:8]:
            label = c["display_name"] or str(c["telegram_id"])
            status = "待绑定" if c["telegram_id"] < 0 else "已拉黑" if c["blocked"] else "已绑定"
            buttons.append((f"{label[:25]} · {c['service_count']}项 · {status}", f"cl:{c['telegram_id']}"))
        if page:
            buttons.append(("上一页", f"o:clients:{page - 1}"))
        if len(rows) > 8:
            buttons.append(("下一页", f"o:clients:{page + 1}"))
        buttons += [("🚫 黑名单", "o:blocked:0"), ("返回主菜单", "o:home")]
        await show(cb, "客户列表" if rows else "客户列表暂无记录。", keyboard(*buttons))

    @router.callback_query(F.data.regexp(r"^cl:-?[0-9]{1,18}$"))
    async def client_detail(cb: CallbackQuery, state: FSMContext):
        if not owner(cb.from_user.id):
            return
        await acknowledge(cb)
        await state.clear()
        cid = int(cb.data.split(":", 1)[1])
        c = store.get_client(cid)
        if not c:
            await show(cb, "客户不存在。", keyboard(("返回客户列表", "o:clients:0")))
            return
        status = "待绑定" if cid < 0 else "已拉黑（不会收到回复或提醒）" if c["blocked"] else "已绑定"
        buttons = [("查看该客户广告", f"ca:{cid}:0")]
        if cid > 0 and c["started_at"] and not c["blocked"]:
            buttons.append(("➕ 为该客户新增广告", f"aa:pick:{cid}"))
        if cid > 0:
            buttons.append(("解除黑名单" if c["blocked"] else "🚫 加入黑名单",
                            f"ub:{cid}" if c["blocked"] else f"bl:{cid}"))
        buttons += [("🗑 删除客户", f"del:c:{cid}"), ("返回客户列表", "o:clients:0")]
        await show(cb, f"客户：{c['display_name'] or cid}\n状态：{status}\n广告数量：{c['service_count']}",
                   keyboard(*buttons))

    @router.callback_query(F.data.regexp(r"^ca:-?[0-9]{1,18}:[0-9]{1,5}$"))
    async def client_ads(cb: CallbackQuery, state: FSMContext):
        if not owner(cb.from_user.id):
            return
        await acknowledge(cb)
        await state.clear()
        _, cid_text, page_text = cb.data.split(":")
        cid, page = int(cid_text), min(int(page_text), 10000)
        if store.get_client(cid) is None:
            await show(cb, "客户不存在。", keyboard(("返回客户列表", "o:clients:0")))
            return
        services = store.services(client_id=cid, offset=page * 8, limit=9)
        buttons = [(f"{s['label'][:25]} · {s['expires_on']}", f"s:{s['id']}") for s in services[:8]]
        if page:
            buttons.append(("上一页", f"ca:{cid}:{page-1}"))
        if len(services) > 8:
            buttons.append(("下一页", f"ca:{cid}:{page+1}"))
        if cid > 0:
            c = store.get_client(cid)
            if c and c["started_at"] and not c["blocked"]:
                buttons.append(("➕ 新增广告", f"aa:pick:{cid}"))
        buttons.append(("返回客户", f"cl:{cid}"))
        await show(cb, "该客户的广告" if services else "该客户暂无广告。", keyboard(*buttons))

    @router.callback_query(F.data.regexp(r"^o:blocked:[0-9]{1,5}$"))
    async def blocked_list(cb: CallbackQuery, state: FSMContext):
        if not owner(cb.from_user.id):
            return
        await acknowledge(cb)
        await state.clear()
        page = min(int(cb.data.rsplit(":", 1)[1]), 10000)
        clients = store.blocked_list(offset=page * 8, limit=9)
        rows = [(f"解除：{(c['display_name'] or str(c['telegram_id']))[:30]}", f"ub:{c['telegram_id']}") for c in clients[:8]]
        if page:
            rows.append(("上一页", f"o:blocked:{page-1}"))
        if len(clients) > 8:
            rows.append(("下一页", f"o:blocked:{page+1}"))
        rows.append(("返回客户列表", "o:clients:0"))
        await show(cb, "黑名单（点击可解除）" if clients else "黑名单为空。", keyboard(*rows))

    @router.callback_query(F.data.regexp(r"^(bl|ub):[0-9]{1,18}$"))
    async def block_toggle(cb: CallbackQuery, state: FSMContext):
        if not owner(cb.from_user.id):
            return
        await acknowledge(cb)
        await state.clear()
        action, cid_text = cb.data.split(":")
        cid = int(cid_text)
        try:
            store.set_blocked(cid, action == "bl", owner_id=owner_id)
        except ValueError as exc:
            await show(cb, str(exc), keyboard(("返回客户列表", "o:clients:0")))
            return
        await show(cb, "🚫 已加入黑名单：客户不能通过机器人交互，也不会收到到期提醒。" if action == "bl"
                   else "✅ 已解除黑名单：客户可以继续使用自己的广告菜单。",
                   keyboard(("返回客户", f"cl:{cid}"), ("黑名单列表", "o:blocked:0")))

    @router.callback_query(F.data.regexp(r"^del:(s|c):-?[0-9]{1,18}$"))
    async def delete_prompt(cb: CallbackQuery, state: FSMContext):
        if not owner(cb.from_user.id):
            return
        await acknowledge(cb)
        await state.clear()
        _, kind, target_text = cb.data.split(":")
        target = int(target_text)
        obj = store.get_service(target) if kind == "s" else store.get_client(target)
        if not obj:
            await show(cb, "记录不存在。", keyboard(("返回主菜单", "o:home")))
            return
        token = store.new_deletion_intent("service" if kind == "s" else "client", target)
        if kind == "s":
            message = f"确认删除广告：{obj['label']}（#{target}）？\n广告和续费历史将永久删除。"
        else:
            message = (f"确认删除客户：{obj['display_name'] or target}？\n"
                       f"将同时永久删除该客户的 {obj['service_count']} 条广告和所有历史记录。"
                       "\n如果客户在黑名单中，黑名单记录会保留，可单独解除。")
        await show(cb, message + "\n此确认10分钟内有效。", keyboard(
            ("🗑 确认永久删除", f"delok:{token}"), ("取消", f"delno:{token}")))

    @router.callback_query(F.data.regexp(r"^del(ok|no):[0-9a-f]{32}$"))
    async def delete_confirm(cb: CallbackQuery, state: FSMContext):
        if not owner(cb.from_user.id):
            return
        await acknowledge(cb)
        await state.clear()
        action, token = cb.data.split(":", 1)
        if action == "delno":
            store.cancel_deletion(token)
            await show(cb, "已取消删除。", owner_menu())
            return
        result, kind, target_id, count = store.confirm_deletion(token)
        if result == "applied":
            text = f"✅ 已删除 {'广告' if kind == 'service' else '客户'}，涉及 {count} 条广告。"
        elif result == "already":
            text = "该删除操作已经完成，没有重复执行。"
        else:
            text = "删除确认已过期或记录已经改变；没有删除任何内容。"
        await show(cb, text, owner_menu())

    async def list_page(cb: CallbackQuery, state: FSMContext, *, is_owner: bool, page: int, historical: bool = False):
        await state.clear()
        page = min(max(page, 0), 10000)
        items = store.services(client_id=None if is_owner else cb.from_user.id, offset=page * 8, limit=9)
        page_items = items[:8]
        if not page_items:
            if is_owner and page == 0:
                pending = store.pending_invites()
                if pending:
                    username = (await cb.bot.get_me()).username
                    lines = [f"• {p['client_hint']} · {p['label']} · {p['expires_on']}（待绑定）\n"
                             f"https://t.me/{username}?start={p['token']}" for p in pending[:5]]
                    await show(cb, "尚无已绑定广告。\n\n待绑定：\n" + "\n".join(lines), keyboard(("返回", "o:home")))
                    return
            await show(cb, "暂无广告记录。", keyboard(("返回", "o:home" if is_owner else "c:home")))
            return
        rows = [(f"{s['label']} · {s['expires_on']}",
                 f"{'ch' if historical else 's'}:{s['id']}") for s in page_items]
        if page > 0:
            rows.append(("上一页", f"{'o:ads' if is_owner else 'c:history' if historical else 'c:list'}:{page - 1}"))
        if len(items) > 8:
            rows.append(("下一页", f"{'o:ads' if is_owner else 'c:history' if historical else 'c:list'}:{page + 1}"))
        rows.append(("返回主菜单", "o:home" if is_owner else "c:home"))
        pending_text = ""
        if is_owner and page == 0:
            pending = store.pending_invites(limit=10)
            if pending:
                username = (await cb.bot.get_me()).username
                pending_text = "\n\n待绑定客户：\n" + "\n".join(
                    f"• {p['client_hint']} · {p['label']}\nhttps://t.me/{username}?start={p['token']}" for p in pending[:5])
        await show(cb, ("广告列表" if is_owner else "历史记录" if historical else "我的广告") + pending_text, keyboard(*rows))

    @router.callback_query(F.data.regexp(r"^o:(?:list|ads):[0-9]{1,5}$"))
    async def owner_list(cb: CallbackQuery, state: FSMContext):
        if not owner(cb.from_user.id):
            await cb.answer("无权限", show_alert=True)
            return
        await acknowledge(cb)
        await list_page(cb, state, is_owner=True, page=int(cb.data.rsplit(":", 1)[1]))

    @router.callback_query(F.data.regexp(r"^c:(list|history):[0-9]{1,5}$"))
    async def customer_list(cb: CallbackQuery, state: FSMContext):
        await acknowledge(cb)
        await list_page(cb, state, is_owner=False, page=int(cb.data.rsplit(":", 1)[1]), historical=cb.data.startswith("c:history:"))

    @router.callback_query(F.data == "o:due")
    async def owner_due(cb: CallbackQuery, state: FSMContext):
        if not owner(cb.from_user.id):
            await cb.answer("无权限", show_alert=True)
            return
        await acknowledge(cb)
        await state.clear()
        items = store.due_soon(today())
        if not items:
            await show(cb, "未来7天没有即将到期的广告。", keyboard(("返回", "o:home")))
            return
        rows = [(f"{s['label']} · {s['expires_on']}", f"s:{s['id']}") for s in items[:15]]
        rows.append(("返回", "o:home"))
        await show(cb, "未来7天到期的广告", keyboard(*rows))

    @router.callback_query(F.data.regexp(r"^nr:[0-9]{1,18}:[0-9]{1,12}$"))
    async def decline_renewal(cb: CallbackQuery, state: FSMContext):
        # Only a currently bound customer may opt out; the owner cannot do it
        # on a customer's behalf and stale buttons from older cycles are rejected.
        if owner(cb.from_user.id):
            await acknowledge(cb)
            return
        await acknowledge(cb)
        _, sid, cycle = cb.data.split(":")
        status = store.decline_renewal(int(sid), cb.from_user.id, int(cycle))
        if status in ("declined", "already"):
            await show(cb, "✅ 已记录：这条广告不再续费。\n本广告周期不会再发送到期提醒；其他广告不受影响。",
                       keyboard(("我的广告", "c:list:0")))
        else:
            await show(cb, "此提醒已过期或广告已变更，无法操作。", keyboard(("我的广告", "c:list:0")))

    @router.callback_query(F.data.regexp(r"^(s|oh|ch):[0-9]{1,18}$"))
    async def detail(cb: CallbackQuery, state: FSMContext):
        await acknowledge(cb)
        await state.clear()
        kind, num = cb.data.split(":")
        s = store.get_service(int(num))
        is_owner = owner(cb.from_user.id)
        if s is None or (not is_owner and s["client_id"] != cb.from_user.id):
            await show(cb, "记录不存在或无权限。")
            return
        if kind in ("oh", "ch"):
            events = store.history(s["id"], client_id=None if is_owner else cb.from_user.id)
            types = {"created": "创建服务", "renewed": "已续费", "expiry_changed": "调整到期日", "price_changed": "调整价格", "bound": "客户已绑定", "no_renew": "客户选择不再续费"}
            lines = [f"{datetime.fromisoformat(e['created_at']).astimezone(ZONE):%Y-%m-%d %H:%M} {types.get(e['event_type'], e['event_type'])}"
                     + (f" · 到期 {e['new_expiry']}" if e["new_expiry"] else "")
                     + (f" · {e['period_days']}天" if e["period_days"] else "") for e in events]
            await show(cb, f"{s['label']} · 最近记录\n\n" + "\n".join(lines or ["暂无记录"]),
                       keyboard(("返回广告详情", f"s:{s['id']}")))
            return
        declined = store.is_renewal_declined(s["id"], s["cycle"])
        if is_owner:
            kb = keyboard(("✅ 确认续费", f"r:{s['id']}"), ("修改价格", f"ep:{s['id']}"),
                          ("修改到期日", f"ed:{s['id']}"), ("历史记录", f"oh:{s['id']}"),
                          ("🗑 删除广告", f"del:s:{s['id']}"), ("返回广告列表", "o:ads:0"))
        else:
            kb = keyboard(("历史记录", f"ch:{s['id']}"), ("返回列表", "c:list:0"))
        client_summary = f"📄 {s['label']}（#{s['id']}）\n广告到期：{s['expires_on']}（北京时间）"
        suffix = "\n🚫 客户已选择不再续费，本周期不再发送到期提醒。" if declined else ""
        await show(cb, (service_description(s) if is_owner else client_summary) + suffix, kb)

    @router.callback_query(F.data.regexp(r"^e(p|d):[0-9]{1,18}$"))
    async def edit_begin(cb: CallbackQuery, state: FSMContext):
        if not owner(cb.from_user.id):
            await cb.answer("无权限", show_alert=True)
            return
        await acknowledge(cb)
        sid = int(cb.data.split(":", 1)[1])
        service = store.get_service(sid)
        if not service:
            await show(cb, "服务不存在")
            return
        await state.set_state(Edit.value)
        await state.set_data(dict(service_id=sid, version=service["version"],
                                  field="amount_minor" if cb.data.startswith("ep:") else "expires_on"))
        prompt = "请输入新的 USDT 价格，例如 12.50" if cb.data.startswith("ep:") else "请输入新的到期日 YYYY-MM-DD（北京时间）"
        await show(cb, prompt + "\n发送 /cancel 取消")

    @router.message(Edit.value)
    async def edit_value(msg: Message, state: FSMContext):
        if not owner(msg.from_user.id):
            return
        data = await state.get_data()
        try:
            if data["field"] == "amount_minor":
                s = store.get_service(data["service_id"])
                if not s:
                    raise ValueError("服务不存在")
                cents, _ = parse_amount((msg.text or "").strip())
                value = cents
            else:
                value = parse_date(msg.text or "")
            changed = store.edit_service(data["service_id"], data["field"], value, expected_version=data["version"])
        except ValueError as exc:
            await msg.answer(str(exc))
            return
        await state.clear()
        await msg.answer("✅ 已保存" if changed else "服务不存在", reply_markup=keyboard(("查看详情", f"s:{data['service_id']}")))

    @router.callback_query(F.data.regexp(r"^r:[0-9]{1,18}$"))
    async def choose_period(cb: CallbackQuery, state: FSMContext):
        if not owner(cb.from_user.id):
            await cb.answer("无权限", show_alert=True)
            return
        await acknowledge(cb)
        await state.clear()
        sid = int(cb.data[2:])
        if not store.get_service(sid):
            await show(cb, "服务不存在")
            return
        await show(cb, "选择续费周期（确认已收到付款后再提交）", keyboard(
            ("续费7天", f"p:{sid}:7"), ("续费30天", f"p:{sid}:30"),
            ("自定义天数", f"p:{sid}:custom"), ("取消", f"s:{sid}")))

    @router.callback_query(F.data.regexp(r"^p:[0-9]{1,18}:(7|30|custom)$"))
    async def selected_period(cb: CallbackQuery, state: FSMContext):
        if not owner(cb.from_user.id):
            await cb.answer("无权限", show_alert=True)
            return
        await acknowledge(cb)
        _, id_text, period = cb.data.split(":")
        sid = int(id_text)
        await state.clear()
        if period == "custom":
            await state.set_state(CustomPeriod.days)
            await state.update_data(service_id=sid)
            await show(cb, "请输入续费天数（1—3660）\n发送 /cancel 取消")
            return
        text, kb = renewal_confirmation(sid, int(period))
        await show(cb, text, kb)

    def renewal_confirmation(sid: int, days: int):
        s = store.get_service(sid)
        if not s:
            return "服务不存在", None
        try:
            token = store.new_intent(sid, days, expected_version=s["version"])
        except ValueError as exc:
            return str(exc), keyboard(("返回广告详情", f"s:{sid}"))
        return (f"请核对：\n{service_description(s)}\n\n续费：{days}天\n"
                "⚠️ 仅在频道主已经实际收到付款时确认。",
                keyboard(("✅ 已收款，确认续费", f"ok:{token}"), ("取消", f"no:{token}")))

    @router.message(CustomPeriod.days)
    async def custom_period(msg: Message, state: FSMContext):
        if not owner(msg.from_user.id):
            return
        raw = (msg.text or "").strip()
        if not raw.isascii() or not raw.isdecimal() or len(raw) > 4 or not 1 <= int(raw) <= 3660:
            await msg.answer("请输入1—3660之间的整数天数")
            return
        data = await state.get_data()
        await state.clear()
        text, kb = renewal_confirmation(data["service_id"], int(raw))
        await msg.answer(text, reply_markup=kb)

    @router.callback_query(F.data.regexp(r"^(ok|no):[0-9a-f]{32}$"))
    async def renew_confirm(cb: CallbackQuery, state: FSMContext):
        if not owner(cb.from_user.id):
            await cb.answer("无权限", show_alert=True)
            return
        await acknowledge(cb, "处理中…")
        await state.clear()
        action, token = cb.data.split(":")
        if action == "no":
            sid = store.cancel_intent(token)
            text = "已取消续费。" if sid else "此操作已完成或失效。"
            await show(cb, text, keyboard(("返回广告详情", f"s:{sid}")) if sid else owner_menu())
            return
        result, service = store.confirm_renewal(token, today())
        messages = {"applied": "✅ 续费成功，日期已更新", "already": "✅ 该笔续费已确认过（未重复续费）",
                    "stale": "记录已更改或确认已过期，请重新选择续费周期", "missing": "确认链接无效",
                    "out_of_range": "续费后的日期超出支持范围，请选择较短周期"}
        kb = keyboard(("返回广告详情", f"s:{service['id']}")) if service else None
        await show(cb, messages[result] + ("\n\n" + service_description(service) if service else ""), kb)

    @router.callback_query()
    async def unknown(cb: CallbackQuery):
        await cb.answer("按钮无效或已过期，请发送 /start")

    @router.message()
    async def unknown_text(msg: Message):
        uid = msg.from_user.id if msg.from_user else 0
        if owner(uid):
            await msg.answer("请使用下面的菜单；发送 /cancel 可取消输入。", reply_markup=owner_menu())
        # Any free-form customer message is ignored: this bot is not a chat relay.


    dp.include_router(router)
    return dp
