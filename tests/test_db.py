import sqlite3
from pathlib import Path

import pytest

from okura import db


def test_connect_creates_file_and_schema(tmp_path: Path) -> None:
    path = tmp_path / "nested" / "okura.db"
    conn = db.connect(path)
    try:
        assert path.exists()
        assert db.schema_version(conn) == db.SCHEMA_VERSION
        tables = {
            row["name"]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        }
        assert {"items", "stock_events"} <= tables
    finally:
        conn.close()


def test_reopen_keeps_data(db_path: Path) -> None:
    conn = db.connect(db_path)
    with conn:
        conn.execute(
            "INSERT INTO items (category, name, quantity, added_on)"
            " VALUES ('food', '豆腐', 1, '2026-12-12T08:30:00+09:00')"
        )
    conn.close()

    conn = db.connect(db_path)
    try:
        assert conn.execute("SELECT count(*) FROM items").fetchone()[0] == 1
    finally:
        conn.close()


def test_default_path_follows_env(db_path: Path) -> None:
    assert db.default_path() == db_path


def test_default_path_without_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv(db.DB_ENV)
    monkeypatch.setenv("HOME", str(tmp_path))
    assert db.default_path() == tmp_path / ".local" / "share" / "okura" / "okura.db"


def test_foreign_keys_are_enforced(conn: sqlite3.Connection) -> None:
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO stock_events (item_id, kind, delta, at, source)"
            " VALUES (999, 'add', 1, '2026-12-12T08:30:00+09:00', 'cli')"
        )


def test_check_constraints_reject_bad_values(conn: sqlite3.Connection) -> None:
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO items (category, name, quantity, added_on)"
            " VALUES ('food', '豆腐', -1, '2026-12-12T08:30:00+09:00')"
        )
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO items (category, name, quantity, location, added_on)"
            " VALUES ('food', '豆腐', 1, '冷蔵庫', '2026-12-12T08:30:00+09:00')"
        )


def test_newer_schema_is_rejected(db_path: Path) -> None:
    conn = sqlite3.connect(db_path)
    conn.execute(f"PRAGMA user_version = {db.SCHEMA_VERSION + 1:d}")
    conn.close()
    with pytest.raises(RuntimeError, match="より新しい"):
        db.connect(db_path)


def test_failed_migration_rolls_back(db_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    broken = (*db.MIGRATIONS, "CREATE TABLE extra (id INTEGER); THIS IS NOT SQL;")
    monkeypatch.setattr(db, "MIGRATIONS", broken)
    monkeypatch.setattr(db, "SCHEMA_VERSION", len(broken))
    with pytest.raises(sqlite3.OperationalError):
        db.connect(db_path)

    conn = sqlite3.connect(db_path)
    try:
        assert db.schema_version(conn) == len(broken) - 1
        names = {row[0] for row in conn.execute("SELECT name FROM sqlite_master")}
        assert "extra" not in names
    finally:
        conn.close()
