from subprocess import run
import sqlite3
import sys

from botapp.store import Store


def test_online_backup(tmp_path):
    db = tmp_path / "澳门数据 #1" / "bot.sqlite"
    store = Store(db)
    store.create_service(999999, "A", 200, "USDT", "2026-12-01")
    result = run([sys.executable, "scripts/backup.py", str(db), str(tmp_path / "backups")],
                 capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    snapshots = list((tmp_path / "backups").glob("*.sqlite"))
    assert len(snapshots) == 1
    with sqlite3.connect(snapshots[0]) as conn:
        assert conn.execute("SELECT COUNT(*) FROM services").fetchone()[0] == 1
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    restored = Store(snapshots[0])
    restored.create_service(999999, "restored only", 400, "USDT", "2026-12-02")
    assert len(restored.services()) == 2 and len(store.services()) == 1


def test_health_does_not_create_file(tmp_path, monkeypatch):
    from botapp.health import main

    db = tmp_path / "health #1.sqlite"
    monkeypatch.setenv("DB_PATH", str(db))
    assert main() == 1 and not db.exists()
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE unrelated (x)")
    assert main() == 1
    Store(db)
    assert main() == 0
