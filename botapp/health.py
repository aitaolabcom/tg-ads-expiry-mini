"""Read-only check for the initialized Mini database."""
import os
import sqlite3
from contextlib import closing
from pathlib import Path


def main() -> int:
    path = Path(os.environ.get("DB_PATH", "/data/bot.sqlite")).resolve()
    try:
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
            db.execute("SELECT 1 FROM runtime_state LIMIT 1")
            if db.execute("PRAGMA journal_mode").fetchone()[0] != "wal":
                return 1
            return int(db.execute("PRAGMA quick_check").fetchall() != [("ok",)])
    except sqlite3.Error:
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
