"""Environment-only configuration; no secrets stored in source code."""
import os
from pathlib import Path

MAX_TELEGRAM_ID = (1 << 52) - 1


def parse_user_id(value: str) -> int:
    if not (value.isascii() and value.isdecimal() and len(value) <= 16 and 0 < int(value) <= MAX_TELEGRAM_ID):
        raise ValueError("请输入有效 Telegram 数字 ID")
    return int(value)


def configuration() -> tuple[str, int, Path]:
    token = os.environ.get("BOT_TOKEN", "").strip()
    owner_text = os.environ.get("OWNER_TELEGRAM_ID", "").strip()
    if ":" not in token:
        raise ValueError("BOT_TOKEN 和 OWNER_TELEGRAM_ID 必须正确设置")
    db_path = Path(os.environ.get("DB_PATH", "/data/bot.sqlite"))
    return token, parse_user_id(owner_text), db_path
