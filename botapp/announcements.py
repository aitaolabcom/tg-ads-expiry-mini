"""One-off owner-approved announcements to bound clients' PRIVATE chats only.

At-most-once delivery: a crash or timeout during an outbound request is
recorded as unknown and is not blindly retried on restart. 429 is a known
rejection and may be retried after Retry-After.
"""
from __future__ import annotations

import asyncio
import logging

from aiogram.exceptions import (
    TelegramAPIError,
    TelegramBadRequest,
    TelegramForbiddenError,
    TelegramRetryAfter,
    TelegramUnauthorizedError,
)

from .store import Store

log = logging.getLogger(__name__)
SEND_INTERVAL_SECONDS = 1.0


async def send_one_announcement(bot, store: Store, owner_id: int) -> str:
    """Send at most one message; return idle/sent/failed/unknown/skipped/retry."""
    item = store.announcement_claim_next()
    if item is None:
        return "idle"
    token, recipient, body = item
    if not store.announcement_is_active(token) or not store.announcement_recipient_allowed(recipient, owner_id):
        store.announcement_complete(token, recipient, "skipped")
        return "skipped"
    try:
        message = await bot.send_message(chat_id=recipient, text="📢 频道主公告\n\n" + body)
    except TelegramRetryAfter as exc:
        # Telegram explicitly rejected this request; it has not been delivered.
        store.announcement_complete(token, recipient, "pending")
        await asyncio.sleep(max(1.0, float(exc.retry_after)))
        return "retry"
    except TelegramUnauthorizedError:
        store.announcement_complete(token, recipient, "failed")
        raise
    except (TelegramBadRequest, TelegramForbiddenError) as exc:
        store.announcement_complete(token, recipient, "failed")
        log.warning("Announcement rejected by Telegram (%s)", type(exc).__name__)
        return "failed"
    except TelegramAPIError as exc:
        # In an ambiguous network/server failure the message may already exist.
        store.announcement_complete(token, recipient, "unknown")
        log.warning("Announcement delivery uncertain (%s)", type(exc).__name__)
        return "unknown"
    except Exception as exc:
        store.announcement_complete(token, recipient, "unknown")
        log.warning("Announcement delivery uncertain (%s)", type(exc).__name__)
        return "unknown"
    else:
        store.announcement_complete(token, recipient, "sent", getattr(message, "message_id", None))
        return "sent"


async def announcement_loop(bot, store: Store, owner_id: int) -> None:
    """Persisted delivery worker, separate from Polling and due reminders."""
    while True:
        outcome = await send_one_announcement(bot, store, owner_id)
        await asyncio.sleep(2.0 if outcome == "idle" else SEND_INTERVAL_SECONDS)
