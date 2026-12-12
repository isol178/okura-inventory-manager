import sqlite3
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from okura import clock, db

TOKYO = ZoneInfo("Asia/Tokyo")
# テストの「今」。日付の境界（JST の 0 時 = UTC の前日 15 時）を確かめやすい時刻にしておく
NOW = datetime(2026, 12, 12, 8, 30, tzinfo=TOKYO)


@pytest.fixture(autouse=True)
def _no_color(monkeypatch: pytest.MonkeyPatch) -> None:
    """CLI 出力の色付け（Python 3.14 の argparse など）を無効にし、環境に依存しない出力にする。"""
    monkeypatch.delenv("FORCE_COLOR", raising=False)
    monkeypatch.delenv("PYTHON_COLORS", raising=False)
    monkeypatch.setenv("NO_COLOR", "1")


@pytest.fixture(autouse=True)
def db_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """テストが実際の DB（~/.local/share/okura）に触れないよう、一時ファイルに向ける。"""
    path = tmp_path / "okura.db"
    monkeypatch.setenv(db.DB_ENV, str(path))
    monkeypatch.delenv(clock.TZ_ENV, raising=False)
    return path


@pytest.fixture
def frozen_now(monkeypatch: pytest.MonkeyPatch) -> datetime:
    """clock.now() を NOW に固定する。"""
    monkeypatch.setattr(clock, "now", lambda: NOW)
    return NOW


@pytest.fixture
def conn(db_path: Path) -> Iterator[sqlite3.Connection]:
    connection = db.connect(db_path)
    yield connection
    connection.close()
