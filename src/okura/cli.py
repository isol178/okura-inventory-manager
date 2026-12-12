"""コマンドラインのエントリポイント。

フェーズ0（docs/concept.md §10）の手入力用。在庫の登録・増減・一覧と、期限が近いものの一覧を出す。
``serve`` はフェーズ1の、スマホから在庫を見る Web アプリを起動する。
"""

import argparse
import ipaddress
import math
import os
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
from okura.view import days_label, format_quantity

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

    serve = sub.add_parser(
        "serve",
        help="スマホから在庫を見る Web アプリを起動する",
        description=(
            "スマホから在庫を見る Web アプリを起動する。"
            "環境変数 OKURA_WEB_TOKEN に16文字以上の合言葉を設定しておくこと"
        ),
    )
    serve.add_argument(
        "--host",
        default="127.0.0.1",
        help="待ち受けるアドレス（既定 127.0.0.1。tailscale serve で公開するならこのまま）",
    )
    serve.add_argument("--port", type=_port, default=8000, help="ポート（既定 8000）")

    return parser


def _port(text: str) -> int:
    try:
        value = int(text)
    except ValueError:
        value = -1
    if not 1 <= value <= 65535:
        msg = f"1〜65535 のポート番号で指定すること: {text!r}"
        raise argparse.ArgumentTypeError(msg)
    return value


def _format_item(item: Item, today: date) -> str:
    parts = [f"{item.id:>4}", item.name, format_quantity(item)]
    if item.location is not None:
        parts.append(item.location.value)
    if item.category is Category.CONSUMABLE:
        parts.append("日用品")
    elif item.expires_on is None:
        parts.append("期限なし")
    else:
        exp = item.expires_on
        parts.append(f"期限 {exp.month}/{exp.day}（{days_label((exp - today).days)}）")
    return "  ".join(parts)


def _format_expiring(entry: ExpiringItem) -> str:
    item = entry.item
    return f"{item.id:>4}  {days_label(entry.days_left)}  {item.name}  {format_quantity(item)}"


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
        rest = "使い切った" if item.quantity == 0 else f"残り {format_quantity(item)}"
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


def _is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _serve(args: argparse.Namespace) -> int:
    # Web まわりの依存は serve のときだけ読み込む（CLI の起動を軽く保つ）
    import uvicorn

    from okura.web import TOKEN_ENV, TokenError, create_app

    try:
        app = create_app(token=os.environ.get(TOKEN_ENV, ""), db_path=args.db)
    except TokenError as exc:
        print(f"エラー: {exc}", file=sys.stderr)
        return 1
    if not _is_loopback(args.host):
        print(
            f"注意: {args.host} で待ち受ける。同じネットワークの端末から開けるので、"
            "家の LAN か Tailscale の中だけで使うこと",
            file=sys.stderr,
        )
    print(f"おくらを起動する: http://{args.host}:{args.port}/（止めるときは Ctrl+C）")
    uvicorn.run(app, host=args.host, port=args.port, proxy_headers=True)
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command is None:
        parser.print_help()
        return 0
    if args.command == "serve":
        return _serve(args)
    conn = db.connect(args.db)
    try:
        _COMMANDS[args.command](conn, args)
    except InventoryError as exc:
        print(f"エラー: {exc}", file=sys.stderr)
        return 1
    finally:
        conn.close()
    return 0
