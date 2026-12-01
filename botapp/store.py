"""SQLite-only contract management; no Telegram operations in this module."""
from __future__ import annotations

import json
import re
import sqlite3
import uuid
import secrets
from contextlib import contextmanager
from collections.abc import Iterator
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from .config import MAX_TELEGRAM_ID

INTENT_TTL = timedelta(minutes=15)
DELETE_TTL = timedelta(minutes=10)
OFFSET_MAX_AGE = timedelta(days=6)

DDL = """
CREATE TABLE IF NOT EXISTS runtime_state (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS clients (
  telegram_id INTEGER PRIMARY KEY,
  display_name TEXT NOT NULL DEFAULT '',
  started_at TEXT
);
CREATE TABLE IF NOT EXISTS blocked_clients (
  telegram_id INTEGER PRIMARY KEY CHECK(telegram_id > 0),
  blocked_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS deletion_intents (
  token TEXT PRIMARY KEY,
  target_kind TEXT NOT NULL CHECK(target_kind IN ('service','client')),
  target_id INTEGER NOT NULL,
  expected_snapshot TEXT NOT NULL,
  created_at TEXT NOT NULL,
  consumed_at TEXT
);
CREATE TABLE IF NOT EXISTS pending_bindings (
  token TEXT PRIMARY KEY,
  client_hint TEXT NOT NULL,
  label TEXT NOT NULL,
  amount_minor INTEGER NOT NULL CHECK(amount_minor >= 0),
  expires_on TEXT NOT NULL,
  created_at TEXT NOT NULL,
  claimed_at TEXT,
  claimed_by INTEGER,
  service_id INTEGER
);
CREATE TABLE IF NOT EXISTS announcements (
  token TEXT PRIMARY KEY,
  body TEXT NOT NULL CHECK(length(body) BETWEEN 1 AND 2000),
  status TEXT NOT NULL CHECK(status IN ('draft','active','completed','cancelled')),
  created_at TEXT NOT NULL,
  confirmed_at TEXT,
  finished_at TEXT
);
CREATE TABLE IF NOT EXISTS announcement_deliveries (
  token TEXT NOT NULL REFERENCES announcements(token),
  recipient_id INTEGER NOT NULL CHECK(recipient_id > 0),
  status TEXT NOT NULL CHECK(status IN ('pending','sending','sent','failed','unknown','skipped')),
  message_id INTEGER,
  updated_at TEXT NOT NULL,
  PRIMARY KEY(token,recipient_id)
);
CREATE INDEX IF NOT EXISTS idx_announcement_deliveries_status
  ON announcement_deliveries(status,token);
CREATE TABLE IF NOT EXISTS services (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  client_id INTEGER NOT NULL REFERENCES clients(telegram_id),
  label TEXT NOT NULL,
  amount_minor INTEGER NOT NULL CHECK(amount_minor >= 0),
  currency TEXT NOT NULL,
  expires_on TEXT NOT NULL,
  version INTEGER NOT NULL DEFAULT 0,
  cycle INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_services_due ON services(expires_on);
CREATE INDEX IF NOT EXISTS idx_services_client ON services(client_id);
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  service_id INTEGER NOT NULL REFERENCES services(id),
  event_type TEXT NOT NULL,
  old_expiry TEXT,
  new_expiry TEXT,
  amount_minor INTEGER NOT NULL,
  currency TEXT NOT NULL,
  period_days INTEGER,
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS renewal_intents (
  token TEXT PRIMARY KEY,
  service_id INTEGER NOT NULL REFERENCES services(id),
  expected_version INTEGER NOT NULL,
  period_days INTEGER NOT NULL,
  created_at TEXT NOT NULL,
  consumed_at TEXT
);
CREATE TABLE IF NOT EXISTS reminders (
  service_id INTEGER NOT NULL REFERENCES services(id),
  recipient_id INTEGER NOT NULL,
  expiry_on TEXT NOT NULL,
  cycle INTEGER NOT NULL,
  status TEXT NOT NULL,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  PRIMARY KEY(service_id, recipient_id, cycle)
);
-- v1.0.5: separate per-stage delivery state, preserving all legacy reminder rows.
CREATE TABLE IF NOT EXISTS reminder_deliveries_v2 (
  service_id INTEGER NOT NULL REFERENCES services(id) ON DELETE CASCADE,
  recipient_id INTEGER NOT NULL,
  expiry_on TEXT NOT NULL,
  cycle INTEGER NOT NULL,
  stage TEXT NOT NULL CHECK(stage IN ('d2','d0')),
  status TEXT NOT NULL CHECK(status IN ('sending','sent','failed','unknown','skipped')),
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  PRIMARY KEY(service_id, recipient_id, cycle, stage)
);
CREATE TABLE IF NOT EXISTS reminder_opt_outs (
  service_id INTEGER NOT NULL REFERENCES services(id) ON DELETE CASCADE,
  cycle INTEGER NOT NULL,
  client_id INTEGER NOT NULL,
  declined_at TEXT NOT NULL,
  PRIMARY KEY(service_id,cycle)
);
"""


def timestamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def parse_amount(raw: str) -> tuple[int, str]:
    parts = raw.strip().split()
    if not (len(parts) == 1 or (len(parts) == 2 and parts[1].upper() == "USDT")):
        raise ValueError("请输入 USDT 金额，例如 10 或 10.50")
    try:
        amount = Decimal(parts[0])
    except InvalidOperation as exc:
        raise ValueError("金额格式错误") from exc
    if not amount.is_finite() or amount < 0 or amount > 100_000_000:
        raise ValueError("金额必须为非负且不超过 1 亿")
    if amount != amount.quantize(Decimal("0.01")):
        raise ValueError("金额最多保留两位小数")
    return int(amount * 100), "USDT"


def parse_date(raw: str) -> str:
    value = raw.strip()
    try:
        if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
            raise ValueError
        parsed = date.fromisoformat(value)
    except ValueError as exc:
        raise ValueError("日期请使用 YYYY-MM-DD，例如 2026-12-31") from exc
    if not (2020 <= parsed.year <= 2100):
        raise ValueError("日期范围应在2020—2100年")
    return parsed.isoformat()


def money(cents: int, currency: str = "USDT") -> str:
    if currency != "USDT":
        raise ValueError("只支持 USDT")
    return f"{Decimal(cents) / 100:.2f} USDT"


class Store:
    def __init__(self, filename: str | Path):
        self.filename = str(filename)
        Path(self.filename).parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(DDL)
            # Previous process may have stopped after a claim but before confirmation.
            # An unknown delivery is NOT resent blindly.
            db.execute("UPDATE reminders SET status='unknown',updated_at=? WHERE status='sending'", (timestamp(),))
            db.execute("UPDATE reminder_deliveries_v2 SET status='unknown',updated_at=? WHERE status='sending'", (timestamp(),))
            # A crash after Telegram accepted a broadcast may be indistinguishable
            # from a failed send. Mark in-flight attempts unknown, never auto-resend.
            db.execute("UPDATE announcement_deliveries SET status='unknown',updated_at=? WHERE status='sending'", (timestamp(),))

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        db = sqlite3.connect(self.filename, timeout=10, isolation_level=None)
        try:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA busy_timeout=10000")
            db.execute("PRAGMA foreign_keys=ON")
            yield db
        finally:
            db.close()

    @staticmethod
    def _dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
        return dict(row) if row else None


    def owner_contact_username(self) -> str | None:
        """Owner-defined contact. None=legacy fallback, ''=explicit ID fallback."""
        with self.connect() as db:
            row = db.execute(
                "SELECT value FROM runtime_state WHERE key='owner_contact_username'"
            ).fetchone()
            return row["value"] if row is not None else None

    def set_owner_contact_username(self, username: str) -> None:
        """Durable setting; '' explicitly switches to a Telegram numeric-ID link."""
        if username and not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{4,31}", username, re.ASCII):
            raise ValueError("Telegram 用户名应为 5—32 位英文字母、数字或下划线，并以字母开头")
        with self.connect() as db:
            db.execute(
                "INSERT INTO runtime_state(key,value) VALUES('owner_contact_username',?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (username,)
            )

    def polling_offset(self) -> int | None:
        with self.connect() as db:
            return self._active_offset(db, datetime.now(timezone.utc))

    @staticmethod
    def _active_offset(db: sqlite3.Connection, now: datetime) -> int | None:
        state = dict(db.execute("SELECT key,value FROM runtime_state WHERE key IN ('next_offset','next_offset_at')"))
        recorded = state.get("next_offset_at")
        if recorded and datetime.fromisoformat(recorded) > now - OFFSET_MAX_AGE:
            return int(state["next_offset"])
        return None

    def save_polling_offset(self, offset: int) -> None:
        if offset <= 0:
            raise ValueError("invalid update offset")
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            now = datetime.now(timezone.utc)
            previous = self._active_offset(db, now)
            if previous is None or offset > previous:
                db.executemany("""INSERT INTO runtime_state(key,value) VALUES(?,?)
                                  ON CONFLICT(key) DO UPDATE SET value=excluded.value""",
                               [("next_offset", str(offset)), ("next_offset_at", now.isoformat())])
            db.commit()

    def is_blocked(self, telegram_id: int) -> bool:
        if telegram_id <= 0:
            return False
        with self.connect() as db:
            return db.execute("SELECT 1 FROM blocked_clients WHERE telegram_id=?", (telegram_id,)).fetchone() is not None

    def has_client_access(self, telegram_id: int) -> bool:
        if telegram_id <= 0:
            return False
        with self.connect() as db:
            return db.execute("""SELECT 1 FROM services s WHERE s.client_id=?
                             AND NOT EXISTS(SELECT 1 FROM blocked_clients b WHERE b.telegram_id=s.client_id)
                             LIMIT 1""", (telegram_id,)).fetchone() is not None

    def set_blocked(self, telegram_id: int, blocked: bool, *, owner_id: int) -> bool:
        if telegram_id <= 0 or telegram_id > MAX_TELEGRAM_ID or telegram_id == owner_id:
            raise ValueError("只能拉黑已绑定的非频道主客户")
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if blocked:
                if not db.execute("SELECT 1 FROM services WHERE client_id=?", (telegram_id,)).fetchone():
                    raise ValueError("客户不存在或尚未绑定")
                db.execute("INSERT OR IGNORE INTO blocked_clients(telegram_id,blocked_at) VALUES(?,?)",
                           (telegram_id, timestamp()))
            else:
                db.execute("DELETE FROM blocked_clients WHERE telegram_id=?", (telegram_id,))
            db.commit()
        return blocked

    def blocked_list(self, offset: int = 0, limit: int = 9) -> list[dict[str, Any]]:
        with self.connect() as db:
            return [dict(x) for x in db.execute("""SELECT b.telegram_id,b.blocked_at,
                     COALESCE(c.display_name,'') display_name
                     FROM blocked_clients b LEFT JOIN clients c ON c.telegram_id=b.telegram_id
                     ORDER BY b.blocked_at DESC,b.telegram_id LIMIT ? OFFSET ?""", (limit, offset))]

    def clients(self, offset: int = 0, limit: int = 9) -> list[dict[str, Any]]:
        """One row per client with services; negative IDs denote pending invite placeholders."""
        with self.connect() as db:
            return [dict(x) for x in db.execute("""SELECT c.telegram_id,c.display_name,c.started_at,
                COUNT(s.id) service_count,MAX(CASE WHEN b.telegram_id IS NOT NULL THEN 1 ELSE 0 END) blocked
                FROM clients c JOIN services s ON s.client_id=c.telegram_id
                LEFT JOIN blocked_clients b ON b.telegram_id=c.telegram_id
                GROUP BY c.telegram_id
                ORDER BY (c.telegram_id<0),c.display_name,c.telegram_id LIMIT ? OFFSET ?""",
                (limit, offset))]

    def get_client(self, telegram_id: int) -> dict[str, Any] | None:
        with self.connect() as db:
            row=db.execute("""SELECT c.telegram_id,c.display_name,c.started_at,
                COUNT(s.id) service_count,MAX(CASE WHEN b.telegram_id IS NOT NULL THEN 1 ELSE 0 END) blocked
                FROM clients c JOIN services s ON s.client_id=c.telegram_id
                LEFT JOIN blocked_clients b ON b.telegram_id=c.telegram_id
                WHERE c.telegram_id=? GROUP BY c.telegram_id""", (telegram_id,)).fetchone()
            return self._dict(row)

    def mark_started(self, telegram_id: int, name: str = "") -> bool:
        """Remember /start even if the owner has not added this user yet."""
        clean_name = name[:100]
        if self.is_blocked(telegram_id):
            return False
        with self.connect() as db:
            db.execute("""INSERT INTO clients(telegram_id,display_name,started_at)
                       VALUES(?,?,?)
                       ON CONFLICT(telegram_id) DO UPDATE SET
                         started_at=excluded.started_at,
                         display_name=CASE WHEN excluded.display_name='' THEN clients.display_name
                                           ELSE excluded.display_name END""",
                       (telegram_id, clean_name, timestamp()))
            return db.execute("SELECT 1 FROM services WHERE client_id=? LIMIT 1", (telegram_id,)).fetchone() is not None

    def create_service(self, client_id: int, label: str, amount_minor: int,
                       currency: str, expires_on: str) -> int:
        if not 1 <= len(label.strip()) <= 100 or not 0 < client_id <= MAX_TELEGRAM_ID:
            raise ValueError("客户ID或广告名称无效")
        if currency != "USDT" or not isinstance(amount_minor, int) or amount_minor < 0:
            raise ValueError("价格必须使用 USDT")
        expires_on = parse_date(expires_on)
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("INSERT OR IGNORE INTO clients(telegram_id) VALUES(?)", (client_id,))
            cur = db.execute("INSERT INTO services(client_id,label,amount_minor,currency,expires_on,created_at) VALUES (?,?,?,?,?,?)",
                             (client_id, label.strip(), amount_minor, currency, expires_on, timestamp()))
            service_id = cur.lastrowid
            db.execute("INSERT INTO events(service_id,event_type,new_expiry,amount_minor,currency,created_at) VALUES (?,?,?,?,?,?)",
                       (service_id, "created", expires_on, amount_minor, currency, timestamp()))
            db.commit()
            return int(service_id)

    def bound_clients(self, offset: int = 0, limit: int = 9) -> list[dict[str, Any]]:
        """Existing, activated, non-blacklisted customers eligible for a new ad.

        Pagination is done in SQL so a blacklisted/pending record never creates
        empty gaps in the selection menu.
        """
        with self.connect() as db:
            return [dict(x) for x in db.execute("""SELECT c.telegram_id,c.display_name,c.started_at,
                COUNT(s.id) service_count
                FROM clients c JOIN services s ON s.client_id=c.telegram_id
                WHERE c.telegram_id>0 AND c.started_at IS NOT NULL
                  AND NOT EXISTS(SELECT 1 FROM blocked_clients b WHERE b.telegram_id=c.telegram_id)
                GROUP BY c.telegram_id
                ORDER BY c.display_name,c.telegram_id LIMIT ? OFFSET ?""", (limit, offset))]

    def add_ad_for_bound_client(self, client_id: int, label: str,
                                amount_minor: int, expires_on: str) -> int:
        """Create a separate ad for an existing bound customer, no invite or rebind.

        Guard and insert run within the same SQLite write transaction to avoid
        creating an ad after the customer was removed or blocked.
        """
        if not isinstance(client_id, int) or not 0 < client_id <= MAX_TELEGRAM_ID:
            raise ValueError("请选择已绑定的客户")
        clean_label = label.strip()
        if not 1 <= len(clean_label) <= 100:
            raise ValueError("广告名称请填1—100个字符")
        if not isinstance(amount_minor, int) or not 0 <= amount_minor <= 10_000_000_000:
            raise ValueError("USDT 金额无效")
        expiry = parse_date(expires_on)
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            bound = db.execute("""SELECT 1 FROM clients c WHERE c.telegram_id=?
                AND c.started_at IS NOT NULL
                AND EXISTS(SELECT 1 FROM services s WHERE s.client_id=c.telegram_id)
                AND NOT EXISTS(SELECT 1 FROM blocked_clients b WHERE b.telegram_id=c.telegram_id)""",
                               (client_id,)).fetchone()
            if not bound:
                raise ValueError("客户未绑定、已被拉黑或已删除，请返回客户列表")
            cur = db.execute("""INSERT INTO services
                (client_id,label,amount_minor,currency,expires_on,created_at)
                VALUES(?,?,?,?,?,?)""",
                (client_id, clean_label, amount_minor, "USDT", expiry, timestamp()))
            service_id = int(cur.lastrowid)
            db.execute("""INSERT INTO events
                (service_id,event_type,new_expiry,amount_minor,currency,created_at)
                VALUES(?,?,?,?,?,?)""",
                (service_id, "created", expiry, amount_minor, "USDT", timestamp()))
            db.commit()
            return service_id

    def create_invite(self, client_hint: str, label: str, amount_minor: int, expires_on: str) -> str:
        """Generate a one-time bearer link. The customer privately accepts it via /start."""
        hint = client_hint.strip()
        if not 1 <= len(hint) <= 100 or not 1 <= len(label.strip()) <= 100:
            raise ValueError("客户备注或广告名称无效")
        if hint.startswith("@") and not re.fullmatch(r"@[A-Za-z0-9_]{4,32}", hint):
            raise ValueError("Telegram 用户名格式错误")
        if not isinstance(amount_minor, int) or amount_minor < 0:
            raise ValueError("USDT 金额无效")
        expiry = parse_date(expires_on)
        token = "b_" + secrets.token_urlsafe(18)
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            # Temporary negative client ID: service exists immediately so owner expiry
            # reminders work even before customer activates the private-chat link.
            temp_id = -(int.from_bytes(secrets.token_bytes(7), "big") + 1)
            db.execute("INSERT INTO clients(telegram_id,display_name) VALUES(?,?)", (temp_id, hint))
            cur = db.execute("INSERT INTO services(client_id,label,amount_minor,currency,expires_on,created_at) VALUES(?,?,?,?,?,?)",
                             (temp_id, label.strip(), amount_minor, "USDT", expiry, timestamp()))
            sid = int(cur.lastrowid)
            db.execute("INSERT INTO events(service_id,event_type,new_expiry,amount_minor,currency,created_at) VALUES(?,?,?,?,?,?)",
                       (sid, "created", expiry, amount_minor, "USDT", timestamp()))
            db.execute("INSERT INTO pending_bindings(token,client_hint,label,amount_minor,expires_on,created_at,service_id) VALUES(?,?,?,?,?,?,?)",
                       (token, hint, label.strip(), amount_minor, expiry, timestamp(), sid))
            db.commit()
        return token

    def pending_invites(self, limit: int = 20) -> list[dict[str, Any]]:
        with self.connect() as db:
            return [dict(x) for x in db.execute("SELECT token,client_hint,label,amount_minor,expires_on,created_at FROM pending_bindings WHERE claimed_at IS NULL ORDER BY created_at DESC LIMIT ?", (limit,))]

    def redeem_invite(self, token: str, telegram_id: int, *, username: str = "", display_name: str = "") -> tuple[str, int | None]:
        """Atomic one-time bind. Chat ID comes from authenticated Telegram update, not input."""
        if not token.startswith("b_") or not 0 < telegram_id <= MAX_TELEGRAM_ID:
            return "invalid", None
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM blocked_clients WHERE telegram_id=?", (telegram_id,)).fetchone():
                return "blocked", None
            invite = db.execute("SELECT * FROM pending_bindings WHERE token=?", (token,)).fetchone()
            if invite is None:
                return "invalid", None
            if invite["claimed_at"]:
                return ("already" if invite["claimed_by"] == telegram_id else "used"), invite["service_id"] if invite["claimed_by"] == telegram_id else None
            if datetime.now(timezone.utc) - datetime.fromisoformat(invite["created_at"]) > timedelta(days=30):
                return "expired", None
            if invite["client_hint"].startswith("@") and invite["client_hint"][1:].casefold() != username.casefold():
                return "mismatch", None
            name = ("@" + username if username else display_name)[:100]
            db.execute("""INSERT INTO clients(telegram_id,display_name,started_at) VALUES(?,?,?)
                         ON CONFLICT(telegram_id) DO UPDATE SET started_at=excluded.started_at,
                         display_name=CASE WHEN excluded.display_name='' THEN clients.display_name ELSE excluded.display_name END""",
                       (telegram_id, name, timestamp()))
            sid = int(invite["service_id"])
            svc = db.execute("SELECT client_id FROM services WHERE id=?", (sid,)).fetchone()
            if not svc or svc["client_id"] >= 0:
                return "invalid", None
            db.execute("UPDATE services SET client_id=?,version=version+1 WHERE id=? AND client_id=?",
                       (telegram_id, sid, svc["client_id"]))
            db.execute("DELETE FROM clients WHERE telegram_id=?", (svc["client_id"],))
            db.execute("INSERT INTO events(service_id,event_type,amount_minor,currency,created_at) "
                       "SELECT id,'bound',amount_minor,currency,? FROM services WHERE id=?", (timestamp(), sid))
            db.execute("UPDATE pending_bindings SET claimed_at=?,claimed_by=? WHERE token=? AND claimed_at IS NULL",
                       (timestamp(), telegram_id, token))
            db.commit()
            return "bound", sid

    def get_service(self, service_id: int) -> dict[str, Any] | None:
        with self.connect() as db:
            return self._dict(db.execute("SELECT s.*,c.started_at,c.display_name FROM services s JOIN clients c ON c.telegram_id=s.client_id WHERE s.id=?", (service_id,)).fetchone())

    def services(self, client_id: int | None = None, offset: int = 0, limit: int = 8) -> list[dict[str, Any]]:
        with self.connect() as db:
            if client_id is None:
                rows = db.execute("SELECT * FROM services ORDER BY expires_on,id LIMIT ? OFFSET ?", (limit, offset))
            else:
                rows = db.execute("SELECT * FROM services WHERE client_id=? ORDER BY expires_on,id LIMIT ? OFFSET ?", (client_id, limit, offset))
            return [dict(x) for x in rows]

    def due_soon(self, today: date, within_days: int = 7) -> list[dict[str, Any]]:
        with self.connect() as db:
            return [dict(x) for x in db.execute("SELECT * FROM services WHERE expires_on BETWEEN ? AND ? ORDER BY expires_on,id LIMIT 30",
                    (today.isoformat(), (today + timedelta(days=within_days)).isoformat()))]

    def history(self, service_id: int, client_id: int | None = None, limit: int = 12) -> list[dict[str, Any]]:
        with self.connect() as db:
            if client_id is not None and not db.execute("SELECT 1 FROM services WHERE id=? AND client_id=?", (service_id, client_id)).fetchone():
                return []
            return [dict(x) for x in db.execute("SELECT * FROM events WHERE service_id=? ORDER BY id DESC LIMIT ?", (service_id, limit))]

    def edit_service(self, service_id: int, field: str, value: str | int, *, expected_version: int | None = None) -> bool:
        if field not in ("amount_minor", "expires_on"):
            raise ValueError("不可更改此字段")
        if field == "expires_on":
            value = parse_date(str(value))
        if field == "amount_minor" and (not isinstance(value, int) or value < 0):
            raise ValueError("金额无效")
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM services WHERE id=?", (service_id,)).fetchone()
            if not row:
                db.rollback()
                return False
            if expected_version is not None and row["version"] != expected_version:
                raise ValueError("服务已更新，请返回详情后重新编辑")
            if row[field] == value:
                db.commit()
                return True
            db.execute(f"UPDATE services SET {field}=?,version=version+1,cycle=cycle+? WHERE id=?",
                       (value, 1 if field == "expires_on" else 0, service_id))
            after = dict(row)
            after[field] = value
            db.execute("INSERT INTO events(service_id,event_type,old_expiry,new_expiry,amount_minor,currency,created_at) VALUES(?,?,?,?,?,?,?)",
                       (service_id, "price_changed" if field == "amount_minor" else "expiry_changed",
                        row["expires_on"], after["expires_on"], after["amount_minor"], row["currency"], timestamp()))
            db.commit()
            return True

    def new_intent(self, service_id: int, period_days: int, *, expected_version: int | None = None) -> str:
        if period_days < 1 or period_days > 3660:
            raise ValueError("续费周期须在1到3660天之间")
        token = uuid.uuid4().hex
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            s = db.execute("SELECT version FROM services WHERE id=?", (service_id,)).fetchone()
            if not s:
                raise ValueError("服务不存在")
            if expected_version is not None and s["version"] != expected_version:
                raise ValueError("服务已更新，请重新选择续费周期")
            db.execute("INSERT INTO renewal_intents(token,service_id,expected_version,period_days,created_at) VALUES(?,?,?,?,?)",
                       (token, service_id, s["version"], period_days, timestamp()))
            db.commit()
        return token

    def cancel_intent(self, token: str) -> int | None:
        with self.connect() as db:
            row = db.execute("DELETE FROM renewal_intents WHERE token=? AND consumed_at IS NULL RETURNING service_id", (token,)).fetchone()
            return row[0] if row else None

    def confirm_renewal(self, token: str, today: date) -> tuple[str, dict[str, Any] | None]:
        """Atomic/idempotent; returns applied/already/stale/missing and latest service."""
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            intent = db.execute("SELECT * FROM renewal_intents WHERE token=?", (token,)).fetchone()
            if not intent:
                db.rollback()
                return "missing", None
            row = db.execute("SELECT * FROM services WHERE id=?", (intent["service_id"],)).fetchone()
            if not row:
                db.rollback()
                return "missing", None
            s = dict(row)
            if intent["consumed_at"]:
                db.commit()
                return "already", s
            if (s["version"] != intent["expected_version"] or
                    datetime.now(timezone.utc) - datetime.fromisoformat(intent["created_at"]) >= INTENT_TTL):
                db.commit()
                return "stale", s
            old_date = date.fromisoformat(s["expires_on"])
            new_date = max(old_date, today) + timedelta(days=int(intent["period_days"]))
            if new_date.year > 2100:
                db.rollback()
                return "out_of_range", s
            db.execute("UPDATE services SET expires_on=?,version=version+1,cycle=cycle+1 WHERE id=?", (new_date.isoformat(), s["id"]))
            db.execute("UPDATE renewal_intents SET consumed_at=? WHERE token=?", (timestamp(), token))
            db.execute("INSERT INTO events(service_id,event_type,old_expiry,new_expiry,amount_minor,currency,period_days,created_at) VALUES(?,?,?,?,?,?,?,?)",
                       (s["id"], "renewed", old_date.isoformat(), new_date.isoformat(), s["amount_minor"], s["currency"], intent["period_days"], timestamp()))
            db.commit()
            s["expires_on"] = new_date.isoformat()
            return "applied", s

    @staticmethod
    def _service_snapshot(db: sqlite3.Connection, service_id: int) -> str | None:
        row = db.execute("SELECT id,client_id,version FROM services WHERE id=?", (service_id,)).fetchone()
        return json.dumps(dict(row), sort_keys=True) if row else None

    @staticmethod
    def _client_snapshot(db: sqlite3.Connection, client_id: int) -> str | None:
        if not db.execute("SELECT 1 FROM clients WHERE telegram_id=?", (client_id,)).fetchone():
            return None
        rows = db.execute("SELECT id,version FROM services WHERE client_id=? ORDER BY id", (client_id,))
        return json.dumps([dict(r) for r in rows], sort_keys=True)

    def new_deletion_intent(self, kind: str, target_id: int) -> str:
        if kind not in ("service", "client"):
            raise ValueError("无效的删除类型")
        token = uuid.uuid4().hex
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            snap = (self._service_snapshot(db, target_id) if kind == "service"
                    else self._client_snapshot(db, target_id))
            if snap is None:
                raise ValueError("记录已不存在")
            db.execute("""INSERT INTO deletion_intents
                 (token,target_kind,target_id,expected_snapshot,created_at) VALUES(?,?,?,?,?)""",
                 (token, kind, target_id, snap, timestamp()))
            db.commit()
        return token

    def cancel_deletion(self, token: str) -> bool:
        with self.connect() as db:
            return db.execute("DELETE FROM deletion_intents WHERE token=? AND consumed_at IS NULL",
                              (token,)).rowcount > 0

    @staticmethod
    def _delete_service_rows(db: sqlite3.Connection, service_id: int) -> None:
        row=db.execute("SELECT client_id FROM services WHERE id=?", (service_id,)).fetchone()
        if not row:
            return
        old_client=row["client_id"]
        for table in ("events", "renewal_intents", "reminders", "reminder_deliveries_v2", "reminder_opt_outs"):
            db.execute(f"DELETE FROM {table} WHERE service_id=?", (service_id,))
        db.execute("DELETE FROM pending_bindings WHERE service_id=?", (service_id,))
        db.execute("DELETE FROM services WHERE id=?", (service_id,))
        if old_client < 0:
            db.execute("DELETE FROM clients WHERE telegram_id=? AND NOT EXISTS"
                       "(SELECT 1 FROM services WHERE client_id=?)", (old_client, old_client))

    def confirm_deletion(self, token: str) -> tuple[str, str | None, int | None, int]:
        """Atomic, stale-safe hard delete; caller must be channel owner."""
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            intent=db.execute("SELECT * FROM deletion_intents WHERE token=?", (token,)).fetchone()
            if not intent:
                return "missing", None, None, 0
            kind, target_id = intent["target_kind"], intent["target_id"]
            if intent["consumed_at"]:
                return "already", kind, target_id, 0
            if datetime.now(timezone.utc)-datetime.fromisoformat(intent["created_at"]) >= DELETE_TTL:
                return "stale", kind, target_id, 0
            current = (self._service_snapshot(db, target_id) if kind == "service"
                       else self._client_snapshot(db, target_id))
            if current is None or current != intent["expected_snapshot"]:
                return "stale", kind, target_id, 0
            if kind == "service":
                self._delete_service_rows(db, target_id)
                count = 1
            else:
                service_ids = [x[0] for x in db.execute("SELECT id FROM services WHERE client_id=?", (target_id,))]
                for sid in service_ids:
                    self._delete_service_rows(db, sid)
                db.execute("DELETE FROM clients WHERE telegram_id=?", (target_id,))
                # Blacklist entry is intentionally retained, preventing a deleted banned
                # user from rejoining with an old invitation link.
                count=len(service_ids)
            db.execute("UPDATE deletion_intents SET consumed_at=? WHERE token=?", (timestamp(), token))
            db.commit()
            return "applied", kind, target_id, count

    # ----- v1.0.5: only D-2 and D0, each at most once per current service cycle. -----

    def is_renewal_declined(self, service_id: int, cycle: int) -> bool:
        with self.connect() as db:
            return db.execute("SELECT 1 FROM reminder_opt_outs WHERE service_id=? AND cycle=?",
                              (service_id, cycle)).fetchone() is not None

    def decline_renewal(self, service_id: int, client_id: int, cycle: int) -> str:
        """An authenticated bound customer can opt out of reminders for ONE service cycle.

        Deliberately leaves the service and renewal history intact, and never changes
        the expiry date. An owner renewal/expiry change increments `cycle` and resets
        opt-out for the new term.
        """
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("""SELECT s.*,c.started_at FROM services s JOIN clients c
                ON c.telegram_id=s.client_id WHERE s.id=?""", (service_id,)).fetchone()
            if row is None or client_id <= 0 or row["client_id"] != client_id or row["started_at"] is None:
                return "forbidden"
            if db.execute("SELECT 1 FROM blocked_clients WHERE telegram_id=?", (client_id,)).fetchone():
                return "forbidden"
            if row["cycle"] != cycle:
                return "stale"
            cur = db.execute("""INSERT OR IGNORE INTO reminder_opt_outs
                (service_id,cycle,client_id,declined_at) VALUES (?,?,?,?)""",
                (service_id, cycle, client_id, timestamp()))
            if cur.rowcount:
                db.execute("""INSERT INTO events
                    (service_id,event_type,old_expiry,new_expiry,amount_minor,currency,created_at)
                    VALUES(?,?,?,?,?,?,?)""",
                    (service_id,"no_renew",row["expires_on"],row["expires_on"],
                     row["amount_minor"],row["currency"],timestamp()))
            db.commit()
            return "declined" if cur.rowcount else "already"

    def due_reminders(self, today: date, owner_id: int) -> list[tuple[dict[str, Any], int, str]]:
        """Return eligible notifications for D-2 and D0; no overdue repeats."""
        on_expiry = today.isoformat()
        before_two_days = (today + timedelta(days=2)).isoformat()
        with self.connect() as db:
            rows = db.execute("""SELECT s.*,c.started_at,
                CASE WHEN s.expires_on=? THEN 'd0' ELSE 'd2' END AS stage
                FROM services s JOIN clients c ON c.telegram_id=s.client_id
                WHERE s.expires_on IN (?,?)
                  AND NOT EXISTS (SELECT 1 FROM reminder_opt_outs x
                                  WHERE x.service_id=s.id AND x.cycle=s.cycle)
                ORDER BY s.id""", (on_expiry,on_expiry,before_two_days))
            result: list[tuple[dict[str, Any], int, str]] = []
            for row in rows:
                svc = dict(row)
                stage = svc.pop("stage")
                result.append((svc, owner_id, stage))
                if (svc["client_id"] > 0 and svc["client_id"] != owner_id
                    and svc["started_at"] is not None
                    and not db.execute("SELECT 1 FROM blocked_clients WHERE telegram_id=?",
                                       (svc["client_id"],)).fetchone()):
                    result.append((svc, svc["client_id"], stage))
            return result

    def claim_reminder_stage(self, service_id: int, recipient_id: int,
                             expiry_on: str, cycle: int, stage: str) -> bool:
        """Atomic claim that rechecks service revision and the no-renew choice."""
        if stage not in ("d2", "d0"):
            raise ValueError("无效的提醒阶段")
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            cur = db.execute("""INSERT OR IGNORE INTO reminder_deliveries_v2
                    (service_id,recipient_id,expiry_on,cycle,stage,status,created_at,updated_at)
                    SELECT s.id,?,s.expires_on,s.cycle,?,'sending',?,?
                    FROM services s WHERE s.id=? AND s.expires_on=? AND s.cycle=?
                    AND NOT EXISTS(SELECT 1 FROM reminder_opt_outs x
                                   WHERE x.service_id=s.id AND x.cycle=s.cycle)""",
                    (recipient_id,stage,timestamp(),timestamp(),service_id,expiry_on,cycle))
            db.commit()
            return cur.rowcount == 1

    def complete_reminder_stage(self, service_id: int, recipient_id: int,
                                expiry_on: str, cycle: int, stage: str, status: str) -> None:
        if status not in ("sent", "unknown", "failed", "skipped") or stage not in ("d2", "d0"):
            raise ValueError("状态非法")
        with self.connect() as db:
            db.execute("""UPDATE reminder_deliveries_v2 SET status=?,updated_at=?
                WHERE service_id=? AND recipient_id=? AND expiry_on=? AND cycle=?
                AND stage=? AND status='sending'""",
                (status,timestamp(),service_id,recipient_id,expiry_on,cycle,stage))

    def reminder_stage_statuses(self) -> list[dict[str, Any]]:
        with self.connect() as db:
            return [dict(r) for r in db.execute("""SELECT * FROM reminder_deliveries_v2
                ORDER BY service_id,recipient_id,cycle,stage""")]

    # Legacy v1.0.4 reminder records are retained for audit, not resent.
    def reminder_statuses(self) -> list[dict[str, Any]]:
        with self.connect() as db:
            return [dict(r) for r in db.execute("SELECT * FROM reminders ORDER BY service_id,recipient_id")]


    # ----- Owner-initiated private announcements: never channel posts. -----

    @staticmethod
    def _eligible_recipients(db: sqlite3.Connection, owner_id: int) -> list[int]:
        """Bound customers with active advertising records; one DM per account."""
        return [r[0] for r in db.execute("""
            SELECT DISTINCT c.telegram_id FROM clients c
            WHERE c.telegram_id > 0 AND c.telegram_id != ?
              AND c.started_at IS NOT NULL
              AND EXISTS(SELECT 1 FROM services s WHERE s.client_id=c.telegram_id)
              AND NOT EXISTS(SELECT 1 FROM blocked_clients b WHERE b.telegram_id=c.telegram_id)
            ORDER BY c.telegram_id
        """, (owner_id,))]

    def announcement_recipient_count(self, owner_id: int) -> int:
        with self.connect() as db:
            return len(self._eligible_recipients(db, owner_id))

    def announcement_draft(self, text: str) -> str:
        body = text.strip()
        if not 1 <= len(body) <= 2000:
            raise ValueError("公告正文需为1—2000个字符")
        token = secrets.token_hex(16)
        with self.connect() as db:
            db.execute("""INSERT INTO announcements(token,body,status,created_at)
                          VALUES(?,?,'draft',?)""", (token, body, timestamp()))
        return token

    def announcement_cancel(self, token: str, *, allow_active: bool = False) -> str:
        """Cancel draft or deliberately stop unsent deliveries; in-flight may finish."""
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT status FROM announcements WHERE token=?", (token,)).fetchone()
            if not row:
                return "missing"
            if row["status"] in ("cancelled", "completed"):
                return row["status"]
            if row["status"] == "active" and not allow_active:
                return "active"
            db.execute("UPDATE announcements SET status='cancelled',finished_at=? WHERE token=?",
                       (timestamp(), token))
            db.execute("""UPDATE announcement_deliveries SET status='skipped',updated_at=?
                          WHERE token=? AND status='pending'""", (timestamp(), token))
            db.commit()
            return "cancelled"

    def announcement_confirm(self, token: str, owner_id: int) -> tuple[str, int]:
        """One-time recipient snapshot in a single transaction; duplicate callbacks safe."""
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT status,created_at FROM announcements WHERE token=?", (token,)).fetchone()
            if row is None:
                return "missing", 0
            if row["status"] != "draft":
                count = db.execute("SELECT COUNT(*) FROM announcement_deliveries WHERE token=?", (token,)).fetchone()[0]
                return row["status"], count
            if datetime.now(timezone.utc) - datetime.fromisoformat(row["created_at"]) >= timedelta(minutes=15):
                db.execute("UPDATE announcements SET status='cancelled',finished_at=? WHERE token=?",
                           (timestamp(), token))
                db.commit()
                return "expired", 0
            if db.execute("SELECT 1 FROM announcements WHERE status='active' LIMIT 1").fetchone():
                return "busy", 0
            ids = self._eligible_recipients(db, owner_id)
            if not ids:
                db.execute("UPDATE announcements SET status='cancelled',finished_at=? WHERE token=?",
                           (timestamp(), token))
                db.commit()
                return "empty", 0
            db.executemany("""INSERT INTO announcement_deliveries(token,recipient_id,status,updated_at)
                              VALUES(?,?,'pending',?)""", [(token, uid, timestamp()) for uid in ids])
            db.execute("UPDATE announcements SET status='active',confirmed_at=? WHERE token=?",
                       (timestamp(), token))
            db.commit()
            return "active", len(ids)

    def announcement_status(self, token: str) -> dict[str, Any] | None:
        with self.connect() as db:
            row = db.execute("SELECT token,status,created_at,confirmed_at,finished_at FROM announcements WHERE token=?",
                             (token,)).fetchone()
            if not row:
                return None
            counts = dict(db.execute("""SELECT status,COUNT(*) FROM announcement_deliveries
                                        WHERE token=? GROUP BY status""", (token,)).fetchall())
            return {**dict(row), "total": sum(counts.values()), **{
                key: counts.get(key, 0) for key in ("pending", "sending", "sent", "failed", "unknown", "skipped")
            }}

    def latest_announcement(self) -> dict[str, Any] | None:
        with self.connect() as db:
            row = db.execute("SELECT token FROM announcements WHERE status!='draft' ORDER BY created_at DESC, rowid DESC LIMIT 1").fetchone()
        return self.announcement_status(row[0]) if row else None

    def announcement_claim_next(self) -> tuple[str, int, str] | None:
        """Durably claim exactly one delivery; no concurrent worker can claim it twice."""
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("""SELECT d.token,d.recipient_id,a.body
                FROM announcement_deliveries d JOIN announcements a ON a.token=d.token
                WHERE a.status='active' AND d.status='pending'
                ORDER BY a.confirmed_at,d.recipient_id LIMIT 1""").fetchone()
            if row is None:
                # Complete only campaigns with no pending/in-flight operations.
                db.execute("""UPDATE announcements SET status='completed',finished_at=?
                              WHERE status='active' AND NOT EXISTS(
                                SELECT 1 FROM announcement_deliveries d WHERE d.token=announcements.token
                                AND d.status IN ('pending','sending'))""", (timestamp(),))
                db.commit()
                return None
            db.execute("""UPDATE announcement_deliveries SET status='sending',updated_at=?
                          WHERE token=? AND recipient_id=? AND status='pending'""",
                       (timestamp(), row["token"], row["recipient_id"]))
            db.commit()
            return row["token"], row["recipient_id"], row["body"]

    def announcement_recipient_allowed(self, recipient_id: int, owner_id: int) -> bool:
        if recipient_id == owner_id or recipient_id <= 0:
            return False
        with self.connect() as db:
            return db.execute("""SELECT 1 FROM clients c WHERE c.telegram_id=? AND c.started_at IS NOT NULL
                AND EXISTS(SELECT 1 FROM services s WHERE s.client_id=c.telegram_id)
                AND NOT EXISTS(SELECT 1 FROM blocked_clients b WHERE b.telegram_id=c.telegram_id)
                LIMIT 1""", (recipient_id,)).fetchone() is not None

    def announcement_is_active(self, token: str) -> bool:
        with self.connect() as db:
            return db.execute("SELECT 1 FROM announcements WHERE token=? AND status='active'",
                              (token,)).fetchone() is not None

    def announcement_complete(self, token: str, recipient_id: int, status: str,
                              message_id: int | None = None) -> bool:
        if status not in ("sent", "failed", "unknown", "skipped", "pending"):
            raise ValueError("公告送达状态无效")
        with self.connect() as db:
            # Never re-open completed deliveries, even on repeated handler invocations.
            result = db.execute("""UPDATE announcement_deliveries SET status=?,message_id=?,updated_at=?
                WHERE token=? AND recipient_id=? AND status='sending'""",
                (status, message_id, timestamp(), token, recipient_id))
            return result.rowcount == 1
