"""Fail-closed live entrypoint: never starts Telegram without explicit consent."""
from __future__ import annotations

import asyncio
import logging
import os
import signal

from aiogram import Bot
from aiogram.exceptions import (
    TelegramAPIError, TelegramConflictError, TelegramRetryAfter, TelegramUnauthorizedError,
)

from .announcements import announcement_loop
from .config import configuration
from .reminders import reminder_loop
from .store import Store
from .telegram_bot import make_dispatcher

log = logging.getLogger(__name__)


async def private_polling(bot: Bot, dp, store: Store, ready: asyncio.Event | None = None) -> None:
    """Handle updates in order, persisting cursor; 409 fails closed instead of retrying."""
    while True:
        offset = store.polling_offset()
        try:
            updates = await bot.get_updates(
                offset=offset, limit=50, timeout=20,
                request_timeout=30, allowed_updates=["message", "callback_query"])
        except TelegramConflictError as exc:
            raise RuntimeError("Telegram 409：检测到其他 Poller，停止本进程") from exc
        except TelegramUnauthorizedError as exc:
            raise RuntimeError("Telegram Bot Token 无效，停止本进程") from exc
        except TelegramRetryAfter as exc:
            await asyncio.sleep(max(1, exc.retry_after))
            continue
        except TelegramAPIError:
            log.warning("Telegram polling temporarily failed; retrying after delay")
            await asyncio.sleep(3)
            continue
        if ready is not None:
            ready.set()
        for update in sorted(updates, key=lambda item: item.update_id):
            if offset is not None and update.update_id < offset:
                continue
            # Await handler before advancing offset, including transaction/response path.
            try:
                await dp.feed_update(bot, update)
            except TelegramUnauthorizedError:
                raise RuntimeError("Telegram Bot Token 无效，停止本进程") from None
            except TelegramAPIError as exc:
                # A reply may have reached Telegram or followed a committed write.
                # Leave the original result intact and do not replay the update.
                log.warning("Telegram interaction reply failed: %s", type(exc).__name__)
            offset = update.update_id + 1
            store.save_polling_offset(offset)


async def main() -> None:
    if os.environ.get("ALLOW_LIVE") != "YES":
        raise RuntimeError("安全门禁：默认离线；需明确设置 ALLOW_LIVE=YES 才能联网")
    token, owner_id, path = configuration()
    store = Store(path)
    bot = Bot(token)
    try:
        info = await bot.get_webhook_info()
        identity = await bot.get_me()
        if not identity.is_bot or identity.id != bot.id:
            raise RuntimeError("Bot 身份校验失败，拒绝启动")
        if info.url:
            raise RuntimeError("存在 Webhook，拒绝启动；不会自动删除")
        if info.pending_update_count:
            # Existing legitimate owner /start messages are processed by normal Polling;
            # never discard pending updates or bypass normal handler authorization.
            log.info("Telegram pending updates=%s; processing normally", info.pending_update_count)
        log.info("Telegram identity verified: id=%s username=%s", identity.id, identity.username)
        dp = make_dispatcher(store, owner_id)
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(sig, stop.set)
            except NotImplementedError:
                break  # asyncio.run handles Ctrl-C on Windows.
        ready = asyncio.Event()

        async def reminders_after_poll():
            await ready.wait()
            await reminder_loop(bot, store, owner_id)

        async def announcements_after_poll():
            await ready.wait()
            await announcement_loop(bot, store, owner_id)

        poll_task = asyncio.create_task(private_polling(bot, dp, store, ready))
        reminders_task = asyncio.create_task(reminders_after_poll())
        announcements_task = asyncio.create_task(announcements_after_poll())
        stop_task = asyncio.create_task(stop.wait())
        running = (poll_task, reminders_task, announcements_task, stop_task)
        try:
            finished, _ = await asyncio.wait(running, return_when=asyncio.FIRST_COMPLETED)
            for task in (poll_task, reminders_task, announcements_task):
                if task in finished:
                    await task  # Propagate fatal exception, e.g. another Poller.
        finally:
            for task in running:
                task.cancel()
            await asyncio.gather(*running, return_exceptions=True)
    finally:
        await bot.session.close()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    try:
        asyncio.run(main())
    except (RuntimeError, ValueError) as exc:
        logging.error("启动已停止：%s", exc)
        raise SystemExit(2) from None
    except TelegramAPIError as exc:
        logging.error("Telegram 启动失败：%s", type(exc).__name__)
        raise SystemExit(2) from None
