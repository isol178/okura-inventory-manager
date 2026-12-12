"""コマンドラインのエントリポイント。

フェーズ0（docs/concept.md §10）の手入力用。在庫の登録・増減・一覧と、期限が近いものの一覧を出す。
"""

import argparse
import math
import sqlite3
import sys
from collections.abc import Callable, Sequence
from datetime import date, timedelta
from pathlib import Path

from okura import __version__, clock, db
from okura.inventory import (
    Category,
    ExpiringItem,
    InventoryError,
    Item,
    Location,
    add_item,
    adjust_item,
    consume_item,
    discard_item,
    expiring_soon,
    list_stock,
    restock_item,
)

type _Command = Callable[[sqlite3.Connection, argparse.Namespace], None]


def _quantity(text: str) -> float:
    try:
        value = float(text)
    except ValueError:
        value = math.nan
    if not math.isfinite(value):
        msg = f"数値で指定すること: {text!r}"
        raise argparse.ArgumentTypeError(msg)
    return value


def _iso_date(text: str) -> date:
    try:
        return date.fromisoformat(text)
    except ValueError:
        msg = f"日付は YYYY-MM-DD で指定すること: {text!r}"
        raise argparse.ArgumentTypeError(msg) from None


def _non_negative_int(text: str) -> int:
    try:
        value = int(text)
    except ValueError:
        value = -1
    if value < 0:
        msg = f"0 以上の整数で指定すること: {text!r}"
        raise argparse.ArgumentTypeError(msg)
    return value


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="okura", description="台所の在庫係エージェント")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument(
        "--db",
        type=Path,
        help=f"DB ファイル（既定は環境変数 {db.DB_ENV}、なければ ~/.local/share/okura/okura.db）",
    )
    sub = parser.add_subparsers(dest="command", metavar="<command>")

    add = sub.add_parser("add", help="在庫を登録する", description="在庫を登録する")
    add.add_argument("name", help="品名")
    add.add_argument("quantity", type=_quantity, help="数量")
    add.add_argument("unit", nargs="?", default="", help="単位（個・g・パックなど）")
    when = add.add_mutually_exclusive_group()
    when.add_argument("--expires", type=_iso_date, metavar="YYYY-MM-DD", help="期限")
    when.add_argument(
        "--in-days", type=_non_negative_int, metavar="N", help="期限は今日から N 日後"
    )
    add.add_argument("--location", choices=[loc.value for loc in Location], help="置き場所")
    add.add_argument(
        "--consumable", action="store_true", help="食材ではなく日用品（消耗品）として登録する"
    )
    add.add_argument("--note", help="メモ（履歴に残る）")

    ls = sub.add_parser("list", help="在庫を一覧する", description="在庫を期限の近い順に一覧する")
    kind = ls.add_mutually_exclusive_group()
    kind.add_argument("--food", action="store_true", help="食材だけ")
    kind.add_argument("--consumable", action="store_true", help="日用品だけ")

    exp = sub.add_parser(
        "expiring",
        help="期限が近いものを一覧する",
        description="期限が近いもの（期限切れを含む）を一覧する",
    )
    exp.add_argument(
        "--days",
        type=_non_negative_int,
        default=3,
        metavar="N",
        help="今日から N 日以内（既定 3）",
    )

    for name, help_text, required in (
        ("use", "使った分を減らす（数量を省くと使い切り）", False),
        ("discard", "捨てた分を減らす（数量を省くと全部）", False),
        ("restock", "補充した分を足す", True),
        ("adjust", "棚卸しで実物の数に合わせる", True),
    ):
        p = sub.add_parser(name, help=help_text, description=help_text)
        p.add_argument("id", type=int, help="在庫の ID（list で確認）")
        if required:
            p.add_argument("quantity", type=_quantity, help="数量")
        else:
            p.add_argument("quantity", type=_quantity, nargs="?", help="数量（省略可）")
        p.add_argument("--note", help="メモ（履歴に残る）")

    return parser


def _format_quantity(item: Item) -> str:
    return f"{item.quantity:g}{item.unit}"


def _days_label(days_left: int) -> str:
    if days_left < 0:
        return f"{-days_left}日過ぎ"
    if days_left == 0:
        return "今日まで"
    return f"あと{days_left}日"


def _format_item(item: Item, today: date) -> str:
    parts = [f"{item.id:>4}", item.name, _format_quantity(item)]
    if item.location is not None:
        parts.append(item.location.value)
    if item.category is Category.CONSUMABLE:
        parts.append("日用品")
    elif item.expires_on is None:
        parts.append("期限なし")
    else:
        exp = item.expires_on
        parts.append(f"期限 {exp.month}/{exp.day}（{_days_label((exp - today).days)}）")
    return "  ".join(parts)


def _format_expiring(entry: ExpiringItem) -> str:
    item = entry.item
    return f"{item.id:>4}  {_days_label(entry.days_left)}  {item.name}  {_format_quantity(item)}"


def _cmd_add(conn: sqlite3.Connection, args: argparse.Namespace) -> None:
    today = clock.today()
    expires_on: date | None = args.expires
    if args.in_days is not None:
        expires_on = today + timedelta(days=args.in_days)
    item = add_item(
        conn,
        name=args.name,
        quantity=args.quantity,
        unit=args.unit,
        category=Category.CONSUMABLE if args.consumable else Category.FOOD,
        expires_on=expires_on,
        location=Location(args.location) if args.location else None,
        at=clock.now(),
        note=args.note,
    )
    print(f"登録した: {_format_item(item, today)}")


def _cmd_list(conn: sqlite3.Connection, args: argparse.Namespace) -> None:
    category = None
    if args.food:
        category = Category.FOOD
    elif args.consumable:
        category = Category.CONSUMABLE
    items = list_stock(conn, category)
    if not items:
        print("在庫はない")
        return
    today = clock.today()
    for item in items:
        print(_format_item(item, today))


def _cmd_expiring(conn: sqlite3.Connection, args: argparse.Namespace) -> None:
    entries = expiring_soon(conn, today=clock.today(), within_days=args.days)
    if not entries:
        print(f"{args.days}日以内に期限が来るものはない")
        return
    for entry in entries:
        print(_format_expiring(entry))


def _change(action: Callable[..., Item], verb: str) -> _Command:
    def run(conn: sqlite3.Connection, args: argparse.Namespace) -> None:
        item = action(conn, args.id, args.quantity, at=clock.now(), note=args.note)
        rest = "使い切った" if item.quantity == 0 else f"残り {_format_quantity(item)}"
        print(f"{verb}: {item.name}（{rest}）")

    return run


_COMMANDS: dict[str, _Command] = {
    "add": _cmd_add,
    "list": _cmd_list,
    "expiring": _cmd_expiring,
    "use": _change(consume_item, "使った"),
    "discard": _change(discard_item, "捨てた"),
    "restock": _change(restock_item, "補充した"),
    "adjust": _change(adjust_item, "数を合わせた"),
}


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command is None:
        parser.print_help()
        return 0
    conn = db.connect(args.db)
    try:
        _COMMANDS[args.command](conn, args)
    except InventoryError as exc:
        print(f"エラー: {exc}", file=sys.stderr)
        return 1
    finally:
        conn.close()
    return 0
