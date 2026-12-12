"""在庫の登録・増減・一覧。期限や残量の判定は決定的なコードで行う（設計原則1）。

数量を変える操作は、必ず ``stock_events`` に理由（kind）つきで記録する。
"""

import sqlite3
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from enum import StrEnum

# 浮動小数の誤差（0.1 + 0.2 など）が在庫に残らないよう、数量はこの桁で丸める
_QUANTITY_DIGITS = 6


class Category(StrEnum):
    FOOD = "food"
    CONSUMABLE = "consumable"


class Location(StrEnum):
    FRIDGE = "冷蔵"
    FREEZER = "冷凍"
    PANTRY = "常温"
    SHELF = "日用品棚"


class Status(StrEnum):
    ACTIVE = "active"
    USED_UP = "used_up"


class EventKind(StrEnum):
    ADD = "add"
    CONSUME = "consume"
    DISCARD = "discard"
    RESTOCK = "restock"
    ADJUST = "adjust"


class Source(StrEnum):
    PHOTO = "photo"
    RECEIPT = "receipt"
    TAP = "tap"
    AGENT = "agent"
    STOCKTAKE = "stocktake"
    CLI = "cli"


class InventoryError(Exception):
    """在庫操作の入力が不正なとき。メッセージはそのまま利用者に見せる。"""


class ItemNotFoundError(InventoryError):
    def __init__(self, item_id: int) -> None:
        super().__init__(f"ID {item_id} の在庫はない")
        self.item_id = item_id


@dataclass(frozen=True, slots=True)
class Item:
    id: int
    category: Category
    name: str
    quantity: float
    unit: str
    expires_on: date | None
    location: Location | None
    status: Status
    added_on: datetime


@dataclass(frozen=True, slots=True)
class StockEvent:
    id: int
    item_id: int
    kind: EventKind
    delta: float
    at: datetime
    source: Source
    note: str | None


@dataclass(frozen=True, slots=True)
class ExpiringItem:
    item: Item
    days_left: int
    """期限までの日数。0 は今日まで、負の数は期限切れ。"""


def _round(quantity: float) -> float:
    return round(quantity, _QUANTITY_DIGITS)


def _require_aware(at: datetime) -> None:
    if at.tzinfo is None or at.utcoffset() is None:
        msg = "時刻はタイムゾーン付きで渡すこと"
        raise ValueError(msg)


def _require_positive(quantity: float) -> None:
    if not quantity > 0:
        msg = f"数量は 0 より大きくすること（{quantity:g}）"
        raise InventoryError(msg)


def _item_from_row(row: sqlite3.Row) -> Item:
    expires_on = row["expires_on"]
    location = row["location"]
    return Item(
        id=int(row["id"]),
        category=Category(row["category"]),
        name=str(row["name"]),
        quantity=float(row["quantity"]),
        unit=str(row["unit"]),
        expires_on=date.fromisoformat(expires_on) if expires_on is not None else None,
        location=Location(location) if location is not None else None,
        status=Status(row["status"]),
        added_on=datetime.fromisoformat(row["added_on"]),
    )


def _event_from_row(row: sqlite3.Row) -> StockEvent:
    note = row["note"]
    return StockEvent(
        id=int(row["id"]),
        item_id=int(row["item_id"]),
        kind=EventKind(row["kind"]),
        delta=float(row["delta"]),
        at=datetime.fromisoformat(row["at"]),
        source=Source(row["source"]),
        note=str(note) if note is not None else None,
    )


def _insert_event(
    conn: sqlite3.Connection,
    *,
    item_id: int,
    kind: EventKind,
    delta: float,
    at: datetime,
    source: Source,
    note: str | None,
) -> None:
    conn.execute(
        "INSERT INTO stock_events (item_id, kind, delta, at, source, note)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        (item_id, kind.value, delta, at.isoformat(), source.value, note),
    )


def get_item(conn: sqlite3.Connection, item_id: int) -> Item:
    row = conn.execute("SELECT * FROM items WHERE id = ?", (item_id,)).fetchone()
    if row is None:
        raise ItemNotFoundError(item_id)
    return _item_from_row(row)


def add_item(
    conn: sqlite3.Connection,
    *,
    name: str,
    quantity: float,
    at: datetime,
    unit: str = "",
    category: Category = Category.FOOD,
    expires_on: date | None = None,
    location: Location | None = None,
    source: Source = Source.CLI,
    note: str | None = None,
) -> Item:
    """在庫を1件登録し、``add`` の履歴を残す。"""
    _require_aware(at)
    name = name.strip()
    if not name:
        msg = "品名が空になっている"
        raise InventoryError(msg)
    _require_positive(quantity)
    quantity = _round(quantity)
    with conn:
        cur = conn.execute(
            "INSERT INTO items (category, name, quantity, unit, expires_on, location, added_on)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                category.value,
                name,
                quantity,
                unit.strip(),
                expires_on.isoformat() if expires_on is not None else None,
                location.value if location is not None else None,
                at.isoformat(),
            ),
        )
        item_id = cur.lastrowid
        if item_id is None:  # INSERT の直後なので起きないはず
            msg = "登録した在庫の ID を取得できなかった"
            raise RuntimeError(msg)
        _insert_event(
            conn,
            item_id=item_id,
            kind=EventKind.ADD,
            delta=quantity,
            at=at,
            source=source,
            note=note,
        )
    return get_item(conn, item_id)


def _apply(
    conn: sqlite3.Connection,
    item: Item,
    *,
    kind: EventKind,
    new_quantity: float,
    at: datetime,
    source: Source,
    note: str | None,
) -> Item:
    new_quantity = _round(new_quantity)
    delta = _round(new_quantity - item.quantity)
    status = Status.ACTIVE if new_quantity > 0 else Status.USED_UP
    with conn:
        conn.execute(
            "UPDATE items SET quantity = ?, status = ? WHERE id = ?",
            (new_quantity, status.value, item.id),
        )
        _insert_event(
            conn, item_id=item.id, kind=kind, delta=delta, at=at, source=source, note=note
        )
    return get_item(conn, item.id)


def _take(
    conn: sqlite3.Connection,
    item_id: int,
    quantity: float | None,
    *,
    kind: EventKind,
    at: datetime,
    source: Source,
    note: str | None,
) -> Item:
    _require_aware(at)
    item = get_item(conn, item_id)
    if item.status is Status.USED_UP:
        msg = f"「{item.name}」（ID {item.id}）はもう使い切っている"
        raise InventoryError(msg)
    if quantity is None:
        quantity = item.quantity
    _require_positive(quantity)
    if _round(quantity) > item.quantity:
        msg = (
            f"「{item.name}」は残り {item.quantity:g}{item.unit}しかない"
            f"（{quantity:g}{item.unit}を減らそうとした）"
        )
        raise InventoryError(msg)
    return _apply(
        conn,
        item,
        kind=kind,
        new_quantity=item.quantity - quantity,
        at=at,
        source=source,
        note=note,
    )


def consume_item(
    conn: sqlite3.Connection,
    item_id: int,
    quantity: float | None = None,
    *,
    at: datetime,
    source: Source = Source.CLI,
    note: str | None = None,
) -> Item:
    """使った分を減らす。数量を省くと残りをすべて使い切ったことにする。"""
    return _take(conn, item_id, quantity, kind=EventKind.CONSUME, at=at, source=source, note=note)


def discard_item(
    conn: sqlite3.Connection,
    item_id: int,
    quantity: float | None = None,
    *,
    at: datetime,
    source: Source = Source.CLI,
    note: str | None = None,
) -> Item:
    """捨てた分を減らす。廃棄回数の集計に使うので、使用とは分けて記録する。"""
    return _take(conn, item_id, quantity, kind=EventKind.DISCARD, at=at, source=source, note=note)


def restock_item(
    conn: sqlite3.Connection,
    item_id: int,
    quantity: float,
    *,
    at: datetime,
    source: Source = Source.CLI,
    note: str | None = None,
) -> Item:
    """補充した分を足す。使い切っていた品も在庫に戻る。"""
    _require_aware(at)
    _require_positive(quantity)
    item = get_item(conn, item_id)
    return _apply(
        conn,
        item,
        kind=EventKind.RESTOCK,
        new_quantity=item.quantity + quantity,
        at=at,
        source=source,
        note=note,
    )


def adjust_item(
    conn: sqlite3.Connection,
    item_id: int,
    actual_quantity: float,
    *,
    at: datetime,
    source: Source = Source.STOCKTAKE,
    note: str | None = None,
) -> Item:
    """棚卸しで実物の数に合わせる。差分を ``adjust`` として記録する。"""
    _require_aware(at)
    if actual_quantity < 0:
        msg = f"数量は 0 以上にすること（{actual_quantity:g}）"
        raise InventoryError(msg)
    item = get_item(conn, item_id)
    return _apply(
        conn,
        item,
        kind=EventKind.ADJUST,
        new_quantity=actual_quantity,
        at=at,
        source=source,
        note=note,
    )


def list_stock(conn: sqlite3.Connection, category: Category | None = None) -> list[Item]:
    """残っている在庫を、期限の近い順に返す。期限なしは最後で、食材、日用品の順に登録順で並べる。"""
    rows = conn.execute(
        "SELECT * FROM items"
        " WHERE status = 'active' AND (:category IS NULL OR category = :category)"
        " ORDER BY expires_on IS NULL, expires_on, category = 'consumable', id",
        {"category": category.value if category is not None else None},
    ).fetchall()
    return [_item_from_row(row) for row in rows]


def expiring_soon(
    conn: sqlite3.Connection, *, today: date, within_days: int = 3
) -> list[ExpiringItem]:
    """期限が ``today`` から ``within_days`` 日以内の在庫を、期限切れも含めて近い順に返す。"""
    if within_days < 0:
        msg = f"日数は 0 以上にすること（{within_days}）"
        raise InventoryError(msg)
    limit = today + timedelta(days=within_days)
    rows = conn.execute(
        "SELECT * FROM items"
        " WHERE status = 'active' AND expires_on IS NOT NULL AND expires_on <= ?"
        " ORDER BY expires_on, id",
        (limit.isoformat(),),
    ).fetchall()
    items = [_item_from_row(row) for row in rows]
    return [
        ExpiringItem(item=item, days_left=(item.expires_on - today).days)
        for item in items
        if item.expires_on is not None
    ]


def history(conn: sqlite3.Connection, item_id: int) -> list[StockEvent]:
    """在庫1件の増減履歴を古い順に返す。"""
    get_item(conn, item_id)
    rows = conn.execute(
        "SELECT * FROM stock_events WHERE item_id = ? ORDER BY at, id", (item_id,)
    ).fetchall()
    return [_event_from_row(row) for row in rows]
