"""SQLite への接続とスキーマの管理。

スキーマの版は ``PRAGMA user_version`` で持ち、``MIGRATIONS`` を順に当てて最新にする。
"""

import os
import sqlite3
from pathlib import Path

DB_ENV = "OKURA_DB"

# 1 要素が 1 版ぶんの変更。既存の要素は書き換えず、変更は末尾に足す。
MIGRATIONS: tuple[str, ...] = (
    # v1: 在庫と在庫の増減履歴（docs/concept.md §6 データモデル）
    """
    CREATE TABLE items (
        id             INTEGER PRIMARY KEY,
        category       TEXT    NOT NULL CHECK (category IN ('food', 'consumable')),
        name           TEXT    NOT NULL CHECK (length(trim(name)) > 0),
        quantity       REAL    NOT NULL CHECK (quantity >= 0),
        unit           TEXT    NOT NULL DEFAULT '',
        expires_on     TEXT,
        location       TEXT    CHECK (location IN ('冷蔵', '冷凍', '常温', '日用品棚')),
        status         TEXT    NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'used_up')),
        added_on       TEXT    NOT NULL,
        reorder_point  REAL,
        lead_time_days INTEGER,
        buy_at         TEXT,
        opened_on      TEXT
    );

    CREATE INDEX items_active_expires ON items (status, expires_on);

    CREATE TABLE stock_events (
        id      INTEGER PRIMARY KEY,
        item_id INTEGER NOT NULL REFERENCES items (id),
        kind    TEXT    NOT NULL
                CHECK (kind IN ('add', 'consume', 'discard', 'restock', 'adjust')),
        delta   REAL    NOT NULL,
        at      TEXT    NOT NULL,
        source  TEXT    NOT NULL
                CHECK (source IN ('photo', 'receipt', 'tap', 'agent', 'stocktake', 'cli')),
        note    TEXT
    );

    CREATE INDEX stock_events_item ON stock_events (item_id, at);
    """,
)

SCHEMA_VERSION = len(MIGRATIONS)


def default_path() -> Path:
    """DB ファイルの場所（環境変数 OKURA_DB、既定は ~/.local/share/okura/okura.db）。"""
    if env := os.environ.get(DB_ENV):
        return Path(env).expanduser()
    return Path.home() / ".local" / "share" / "okura" / "okura.db"


def connect(path: Path | None = None) -> sqlite3.Connection:
    """DB を開き、スキーマを最新にした接続を返す。ファイルがなければ作る。"""
    db_path = path if path is not None else default_path()
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA foreign_keys = ON")
        migrate(conn)
    except BaseException:
        conn.close()
        raise
    return conn


def schema_version(conn: sqlite3.Connection) -> int:
    row = conn.execute("PRAGMA user_version").fetchone()
    return int(row[0])


def migrate(conn: sqlite3.Connection) -> None:
    """未適用のマイグレーションを順に当てる。DB の版がコードより新しければ止める。"""
    current = schema_version(conn)
    if current > SCHEMA_VERSION:
        msg = (
            f"DB のスキーマ（v{current}）がこの版のおくら（v{SCHEMA_VERSION}）より新しい。"
            "おくらを更新すること。"
        )
        raise RuntimeError(msg)
    for version, script in enumerate(MIGRATIONS[current:], start=current + 1):
        # PRAGMA は引数を取れないので、版番号（自前の int）だけを埋め込む
        try:
            conn.executescript(f"BEGIN;\n{script}\nPRAGMA user_version = {version:d};\nCOMMIT;")
        except sqlite3.Error:
            if conn.in_transaction:
                conn.rollback()
            raise
