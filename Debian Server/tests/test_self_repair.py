"""Boot-time self-repair: corrupt database recovery and directory healing."""
import sqlite3
from pathlib import Path

from app import self_repair


def _valid_db(path: Path) -> None:
    connection = sqlite3.connect(path)
    try:
        connection.execute("CREATE TABLE users (username TEXT, role TEXT)")
        connection.execute("INSERT INTO users VALUES ('admin', 'admin')")
        connection.commit()
    finally:
        connection.close()


def _make_hub_layout(root: Path) -> None:
    for name in ("app", "static"):
        (root / name).mkdir(parents=True, exist_ok=True)
    (root / "main.py").write_text("# fixture\n", encoding="utf-8")


def test_self_repair_restores_corrupt_database_from_latest_backup(tmp_path):
    """Corrupt DB is quarantined and replaced by the newest valid backup."""
    _make_hub_layout(tmp_path)
    data = tmp_path / "data"
    data.mkdir()
    (data / "hub.db").write_bytes(b"not a sqlite database")
    backup_dir = tmp_path / "backups" / "20261231_020000_abc"
    backup_dir.mkdir(parents=True)
    _valid_db(backup_dir / "hub.db")

    notes = self_repair.repair_hub(tmp_path)

    assert any("restored database from backup 20261231_020000_abc" in n for n in notes)
    assert self_repair._integrity_ok(data / "hub.db")
    connection = sqlite3.connect(data / "hub.db")
    try:
        assert connection.execute("SELECT username FROM users").fetchone() == ("admin",)
    finally:
        connection.close()
    assert list(data.glob("hub.db.corrupt.*")), "corrupt database must be quarantined"
