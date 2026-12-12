"""現在時刻と「今日」。期限の判定はすべてここを通し、タイムゾーンを明示する。"""

import os
from datetime import date, datetime
from zoneinfo import ZoneInfo

TZ_ENV = "OKURA_TZ"
DEFAULT_TZ = "Asia/Tokyo"


def timezone() -> ZoneInfo:
    """在庫の期限を判定するタイムゾーン（環境変数 OKURA_TZ、既定は Asia/Tokyo）。"""
    return ZoneInfo(os.environ.get(TZ_ENV) or DEFAULT_TZ)


def now() -> datetime:
    """タイムゾーン付きの現在時刻。"""
    return datetime.now(tz=timezone())


def today() -> date:
    """設定したタイムゾーンでの今日の日付。"""
    return now().date()
