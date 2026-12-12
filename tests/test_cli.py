from datetime import datetime
from pathlib import Path

import pytest

from okura import __version__
from okura.cli import main


def _run(capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, str, str]:
    code = main(list(argv))
    out, err = capsys.readouterr()
    return code, out, err


def test_version(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        main(["--version"])
    assert exc.value.code == 0
    assert capsys.readouterr().out.strip() == f"okura {__version__}"


def test_no_args_prints_help(capsys: pytest.CaptureFixture[str]) -> None:
    assert main([]) == 0
    assert "usage: okura" in capsys.readouterr().out


@pytest.mark.usefixtures("frozen_now")
def test_add_list_and_expiring(capsys: pytest.CaptureFixture[str]) -> None:
    code, out, _ = _run(
        capsys, "add", "豆腐", "1", "丁", "--expires", "2026-12-13", "--location", "冷蔵"
    )
    assert code == 0
    assert out == "登録した:    1  豆腐  1丁  冷蔵  期限 12/13（あと1日）\n"

    _run(capsys, "add", "牛乳", "1", "本", "--in-days", "0")
    _run(capsys, "add", "パスタ", "500", "g")
    _run(capsys, "add", "ゴミ袋", "20", "枚", "--consumable", "--location", "日用品棚")
    _run(capsys, "add", "鶏もも", "300", "g", "--expires", "2026-12-20", "--location", "冷凍")

    code, out, _ = _run(capsys, "list")
    assert code == 0
    assert out.splitlines() == [
        "   2  牛乳  1本  期限 12/12（今日まで）",
        "   1  豆腐  1丁  冷蔵  期限 12/13（あと1日）",
        "   5  鶏もも  300g  冷凍  期限 12/20（あと8日）",
        "   3  パスタ  500g  期限なし",
        "   4  ゴミ袋  20枚  日用品棚  日用品",
    ]

    _, out, _ = _run(capsys, "list", "--consumable")
    assert out.splitlines() == ["   4  ゴミ袋  20枚  日用品棚  日用品"]

    code, out, _ = _run(capsys, "expiring")
    assert code == 0
    assert out.splitlines() == [
        "   2  今日まで  牛乳  1本",
        "   1  あと1日  豆腐  1丁",
    ]

    _, out, _ = _run(capsys, "expiring", "--days", "10")
    assert len(out.splitlines()) == 3


@pytest.mark.usefixtures("frozen_now")
def test_quantity_changes(capsys: pytest.CaptureFixture[str]) -> None:
    _run(capsys, "add", "卵", "10", "個", "--expires", "2026-12-11")

    _, out, _ = _run(capsys, "use", "1", "2")
    assert out == "使った: 卵（残り 8個）\n"
    _, out, _ = _run(capsys, "expiring")
    assert out == "   1  1日過ぎ  卵  8個\n"

    _, out, _ = _run(capsys, "adjust", "1", "6")
    assert out == "数を合わせた: 卵（残り 6個）\n"
    _, out, _ = _run(capsys, "discard", "1", "--note", "割れた")
    assert out == "捨てた: 卵（使い切った）\n"
    _, out, _ = _run(capsys, "list")
    assert out == "在庫はない\n"

    _, out, _ = _run(capsys, "restock", "1", "10")
    assert out == "補充した: 卵（残り 10個）\n"


@pytest.mark.usefixtures("frozen_now")
def test_errors_go_to_stderr(capsys: pytest.CaptureFixture[str]) -> None:
    code, out, err = _run(capsys, "use", "99")
    assert (code, out) == (1, "")
    assert err == "エラー: ID 99 の在庫はない\n"

    _run(capsys, "add", "卵", "2", "個")
    code, _, err = _run(capsys, "use", "1", "3")
    assert code == 1
    assert "残り 2個" in err


def test_nothing_to_show(capsys: pytest.CaptureFixture[str]) -> None:
    assert _run(capsys, "list") == (0, "在庫はない\n", "")
    assert _run(capsys, "expiring", "--days", "5") == (0, "5日以内に期限が来るものはない\n", "")


@pytest.mark.parametrize(
    "argv",
    [
        ["add", "豆腐", "abc"],
        ["add", "豆腐", "nan"],
        ["add", "豆腐", "1", "--expires", "12/13"],
        ["add", "豆腐", "1", "--in-days", "-1"],
        ["add", "豆腐", "1", "--expires", "2026-12-13", "--in-days", "1"],
        ["add", "豆腐", "1", "--location", "冷蔵庫"],
        ["expiring", "--days", "x"],
        ["restock", "1"],
    ],
)
def test_invalid_arguments_exit_2(argv: list[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        main(argv)
    assert exc.value.code == 2


def test_db_option_overrides_env(
    tmp_path: Path, db_path: Path, frozen_now: datetime, capsys: pytest.CaptureFixture[str]
) -> None:
    other = tmp_path / "other.db"
    _run(capsys, "--db", str(other), "add", "豆腐", "1")
    assert other.exists()
    assert not db_path.exists()
    assert frozen_now.tzinfo is not None
