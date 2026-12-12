from datetime import timedelta

import pytest

from okura import clock


def test_default_timezone_is_tokyo() -> None:
    assert clock.now().utcoffset() == timedelta(hours=9)


def test_timezone_follows_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(clock.TZ_ENV, "UTC")
    assert clock.now().utcoffset() == timedelta(0)
    assert clock.today() == clock.now().date()
