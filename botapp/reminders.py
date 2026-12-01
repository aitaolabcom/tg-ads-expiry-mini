"""Beijing-time private D-2 and D0 reminders, respecting per-service opt-out.

Each stage/recipient/cycle has a durable at-most-once claim. Ambiguous network
failures are not automatically retried (an SMS-style send cannot be unsent).
"""
from __future__ import annotations

import asyncio
import logging
import os
import re
from datetime import datetime
from zoneinfo import ZoneInfo

from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter, TelegramUnauthorizedError
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from .store import Store, money

log = logging.getLogger(__name__)
BEIJING = ZoneInfo("Asia/Shanghai")


def normalize_contact_username(value: str) -> str:
    """Accept @username / username / https://t.me/username, nothing else."""
    value = value.strip()
    value = re.sub(r"^https://t\.me/", "", value, flags=re.IGNORECASE)
    username = value.removeprefix("@")
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{4,31}", username, flags=re.ASCII):
        raise ValueError("用户名格式不正确。请输入公开 Telegram 用户名（5—32 位），请勿填写机器人或频道账号。")
    return username


def configured_contact_username(store: Store | None = None) -> str:
    """New private-bot setting overrides an optional old .env value."""
    if store is not None:
        saved = store.owner_contact_username()
        if saved is not None:
            return saved  # Explicit '' means use numeric Telegram-ID fallback.
    old = os.environ.get("OWNER_CONTACT_USERNAME", "").strip().lstrip("@")
    if old and re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{4,31}", old, flags=re.ASCII):
        return old
    return ""


def owner_contact_url(owner_id: int, store: Store | None = None) -> str:
    """Direct Telegram private-chat link; Bot never forwards customer messages."""
    username = configured_contact_username(store)
    return f"https://t.me/{username}" if username else f"tg://user?id={owner_id}"


async def send_due_reminders(bot, store: Store, owner_id: int, *, now: datetime | None = None) -> int:
    local = (now or datetime.now(BEIJING)).astimezone(BEIJING)
    if local.hour < 9:
        return 0
    sent = 0
    for service, recipient, stage in store.due_reminders(local.date(), owner_id):
        if recipient != owner_id and store.is_blocked(recipient):
            continue
        key = (service["id"], recipient, service["expires_on"], service["cycle"], stage)
        if not store.claim_reminder_stage(*key):
            continue
        # Check again immediately before sending, in case the customer clicked
        # "不再续费" while this batch was in progress. In-flight sends cannot be recalled.
        if store.is_renewal_declined(service["id"], service["cycle"]):
            store.complete_reminder_stage(*key, "skipped")
            continue
        is_client = recipient != owner_id
        if stage == "d2":
            header = "⏰ 广告即将到期（提前2天提醒）"
            ending = ("广告将在2天后到期。如需续费，请联系频道主。" if is_client
                      else "客户广告将在2天后到期，请留意续费情况。")
        else:
            header = "⚠️ 广告今日到期"
            ending = ("请尽快续费，避免广告有效期过期。" if is_client
                      else "请尽快跟进续费，避免广告有效期过期。")
        text = (f"{header}\n\n"
                f"广告：{service['label']}（#{service['id']}）\n"
                f"到期日：{service['expires_on']}（北京时间）\n")
        if not is_client:
            text += f"价格：{money(service['amount_minor'], 'USDT')}\n"
        text += "\n" + ending
        kwargs = {}
        if is_client:
            # The URL button opens the owner's Telegram profile/chat directly;
            # it does not send anything to the bot or reveal the customer's
            # message. Both stages expose the same two choices.
            kwargs["reply_markup"] = InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="💬 联系频道主续费", url=owner_contact_url(owner_id, store))],
                [InlineKeyboardButton(text="🚫 不再续费", callback_data=f"nr:{service['id']}:{service['cycle']}")],
            ])
        try:
            await bot.send_message(chat_id=recipient, text=text, **kwargs)
        except TelegramUnauthorizedError:
            store.complete_reminder_stage(*key, "failed")
            raise
        except (TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter) as exc:
            store.complete_reminder_stage(*key, "failed")
            log.warning("Reminder rejected: service=%s stage=%s type=%s", service["id"], stage, type(exc).__name__)
            if isinstance(exc, TelegramRetryAfter):
                raise
        except Exception as exc:
            store.complete_reminder_stage(*key, "unknown")
            log.warning("Reminder delivery uncertain: service=%s stage=%s type=%s", service["id"], stage, type(exc).__name__)
        else:
            store.complete_reminder_stage(*key, "sent")
            sent += 1
    return sent


async def reminder_loop(bot, store: Store, owner_id: int, *, interval_seconds: int = 300) -> None:
    while True:
        delay = interval_seconds
        try:
            await send_due_reminders(bot, store, owner_id, now=datetime.now(BEIJING))
        except TelegramRetryAfter as exc:
            delay = max(delay, exc.retry_after)
        await asyncio.sleep(delay)
