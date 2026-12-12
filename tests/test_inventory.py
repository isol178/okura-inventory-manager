import sqlite3
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from okura.inventory import (
    Category,
    EventKind,
    InventoryError,
    ItemNotFoundError,
    Location,
    Source,
    Status,
    add_item,
    adjust_item,
    consume_item,
    discard_item,
    expiring_soon,
    get_item,
    history,
    list_stock,
    restock_item,
)

NOW = datetime(2026, 12, 12, 8, 30, tzinfo=ZoneInfo("Asia/Tokyo"))
TODAY = NOW.date()


def _add(
    conn: sqlite3.Connection,
    name: str,
    quantity: float = 1,
    *,
    unit: str = "",
    category: Category = Category.FOOD,
    expires_on: date | None = None,
) -> int:
    item = add_item(
        conn,
        name=name,
        quantity=quantity,
        unit=unit,
        category=category,
        expires_on=expires_on,
        at=NOW,
    )
    return item.id


def test_add_item_records_event(conn: sqlite3.Connection) -> None:
    item = add_item(
        conn,
        name="  豆腐 ",
        quantity=2,
        unit="丁",
        expires_on=date(2026, 12, 15),
        location=Location.FRIDGE,
        at=NOW,
        note="スーパーで",
    )
    assert item.name == "豆腐"
    assert item.quantity == 2
    assert item.unit == "丁"
    assert item.category is Category.FOOD
    assert item.location is Location.FRIDGE
    assert item.status is Status.ACTIVE
    assert item.added_on == NOW

    [event] = history(conn, item.id)
    assert event.kind is EventKind.ADD
    assert event.delta == 2
    assert event.source is Source.CLI
    assert event.note == "スーパーで"
    assert event.at == NOW


@pytest.mark.parametrize("quantity", [0, -1])
def test_add_item_rejects_non_positive_quantity(conn: sqlite3.Connection, quantity: float) -> None:
    with pytest.raises(InventoryError, match="0 より大きく"):
        add_item(conn, name="豆腐", quantity=quantity, at=NOW)
    assert list_stock(conn) == []


def test_add_item_rejects_blank_name(conn: sqlite3.Connection) -> None:
    with pytest.raises(InventoryError, match="品名"):
        add_item(conn, name="   ", quantity=1, at=NOW)


def test_naive_datetime_is_rejected(conn: sqlite3.Connection) -> None:
    naive = NOW.replace(tzinfo=None)
    with pytest.raises(ValueError, match="タイムゾーン"):
        add_item(conn, name="豆腐", quantity=1, at=naive)


def test_consume_partially_then_fully(conn: sqlite3.Connection) -> None:
    item_id = _add(conn, "牛乳", 1000, unit="ml")
    item = consume_item(conn, item_id, 200, at=NOW)
    assert item.quantity == 800
    assert item.status is Status.ACTIVE

    item = consume_item(conn, item_id, at=NOW)  # 数量を省くと使い切り
    assert item.quantity == 0
    assert item.status is Status.USED_UP
    assert list_stock(conn) == []
    assert [(e.kind, e.delta) for e in history(conn, item_id)] == [
        (EventKind.ADD, 1000),
        (EventKind.CONSUME, -200),
        (EventKind.CONSUME, -800),
    ]


def test_quantities_do_not_drift(conn: sqlite3.Connection) -> None:
    item_id = _add(conn, "米", 0.3, unit="kg")
    consume_item(conn, item_id, 0.1, at=NOW)
    consume_item(conn, item_id, 0.1, at=NOW)
    item = consume_item(conn, item_id, 0.1, at=NOW)
    assert item.quantity == 0
    assert item.status is Status.USED_UP


def test_cannot_take_more_than_left(conn: sqlite3.Connection) -> None:
    item_id = _add(conn, "卵", 3, unit="個")
    with pytest.raises(InventoryError, match="残り 3個"):
        consume_item(conn, item_id, 4, at=NOW)
    assert get_item(conn, item_id).quantity == 3
    assert len(history(conn, item_id)) == 1


def test_cannot_take_from_used_up_item(conn: sqlite3.Connection) -> None:
    item_id = _add(conn, "卵", 1, unit="個")
    discard_item(conn, item_id, at=NOW)
    with pytest.raises(InventoryError, match="使い切っている"):
        consume_item(conn, item_id, at=NOW)


def test_discard_is_recorded_separately(conn: sqlite3.Connection) -> None:
    item_id = _add(conn, "ほうれん草", 1, unit="束")
    discard_item(conn, item_id, at=NOW, note="しなびた")
    event = history(conn, item_id)[-1]
    assert event.kind is EventKind.DISCARD
    assert event.delta == -1
    assert event.note == "しなびた"


def test_restock_revives_used_up_item(conn: sqlite3.Connection) -> None:
    item_id = _add(conn, "洗剤", 1, unit="本", category=Category.CONSUMABLE)
    consume_item(conn, item_id, at=NOW)
    item = restock_item(conn, item_id, 2, at=NOW)
    assert item.quantity == 2
    assert item.status is Status.ACTIVE
    assert history(conn, item_id)[-1].kind is EventKind.RESTOCK


def test_adjust_records_the_difference(conn: sqlite3.Connection) -> None:
    item_id = _add(conn, "卵", 6, unit="個")
    item = adjust_item(conn, item_id, 4, at=NOW)
    assert item.quantity == 4
    event = history(conn, item_id)[-1]
    assert (event.kind, event.delta, event.source) == (EventKind.ADJUST, -2, Source.STOCKTAKE)

    item = adjust_item(conn, item_id, 0, at=NOW)
    assert item.status is Status.USED_UP
    with pytest.raises(InventoryError, match="0 以上"):
        adjust_item(conn, item_id, -1, at=NOW)


def test_unknown_item(conn: sqlite3.Connection) -> None:
    with pytest.raises(ItemNotFoundError, match="ID 42"):
        consume_item(conn, 42, at=NOW)
    with pytest.raises(ItemNotFoundError):
        history(conn, 42)


def test_list_stock_orders_by_expiry_and_filters(conn: sqlite3.Connection) -> None:
    _add(conn, "塩", 1)
    _add(conn, "豆腐", 1, expires_on=TODAY + timedelta(days=2))
    _add(conn, "牛乳", 1, expires_on=TODAY + timedelta(days=1))
    _add(conn, "洗剤", 1, category=Category.CONSUMABLE)

    assert [i.name for i in list_stock(conn)] == ["牛乳", "豆腐", "塩", "洗剤"]
    assert [i.name for i in list_stock(conn, Category.FOOD)] == ["牛乳", "豆腐", "塩"]
    assert [i.name for i in list_stock(conn, Category.CONSUMABLE)] == ["洗剤"]


def test_expiring_soon_includes_expired_and_boundary(conn: sqlite3.Connection) -> None:
    _add(conn, "期限切れ", 1, expires_on=TODAY - timedelta(days=1))
    _add(conn, "今日まで", 1, expires_on=TODAY)
    _add(conn, "3日後", 1, expires_on=TODAY + timedelta(days=3))
    _add(conn, "4日後", 1, expires_on=TODAY + timedelta(days=4))
    _add(conn, "期限なし", 1)
    used = _add(conn, "使い切り", 1, expires_on=TODAY)
    consume_item(conn, used, at=NOW)

    entries = expiring_soon(conn, today=TODAY, within_days=3)
    assert [(e.item.name, e.days_left) for e in entries] == [
        ("期限切れ", -1),
        ("今日まで", 0),
        ("3日後", 3),
    ]
    assert [e.item.name for e in expiring_soon(conn, today=TODAY, within_days=0)] == [
        "期限切れ",
        "今日まで",
    ]
    with pytest.raises(InventoryError):
        expiring_soon(conn, today=TODAY, within_days=-1)


def test_times_keep_their_timezone(conn: sqlite3.Connection) -> None:
    item_id = _add(conn, "豆腐")
    stored = get_item(conn, item_id).added_on
    assert stored == NOW
    assert stored.utcoffset() == timedelta(hours=9)
    assert isinstance(stored, datetime)
