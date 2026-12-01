"""Online-safe SQLite snapshot. Usage: python scripts/backup.py data/bot.sqlite backups"""
from __future__ import annotations

import sqlite3
import sys
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from tempfile import mkstemp
from os import close


def main() -> None:
    if len(sys.argv) != 3:
        raise SystemExit("Usage: python scripts/backup.py <sqlite_db> <backup_dir>")
    source = Path(sys.argv[1]).resolve()
    dest_dir = Path(sys.argv[2]).resolve()
    if not source.is_file():
        raise SystemExit("Database not found: will not create an empty database")
    dest_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    prefix = "tg-renewal-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-"
    handle, path = mkstemp(prefix=prefix, suffix=".partial", dir=dest_dir)
    close(handle)
    temporary = Path(path)
    dest = temporary.with_suffix(".sqlite")
    try:
        with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as src, \
                closing(sqlite3.connect(temporary)) as out:
            src.execute("SELECT 1 FROM services LIMIT 1")
            src.backup(out)
            if out.execute("PRAGMA integrity_check").fetchone()[0] != "ok" or out.execute("PRAGMA foreign_key_check").fetchone():
                raise SystemExit("SQLite backup verification failed")
        temporary.chmod(0o600)
        temporary.rename(dest)
    finally:
        temporary.unlink(missing_ok=True)
    print(f"Backup verified: {dest}")


if __name__ == "__main__":
    main()
