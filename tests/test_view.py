import sqlite3
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from okura.inventory import Category, Location, add_item, list_stock
from okura.view import (
    NEAR_DAYS,
    Urgency,
    build_rows,
    days_label,
    render_login_page,
    render_stock_page,
    row_to_json,
    urgency_of,
)

NOW = datetime(2026, 12, 12, 8, 30, tzinfo=ZoneInfo("Asia/Tokyo"))
TODAY = NOW.date()


def _add(
    conn: sqlite3.Connection,
    name: str,
    *,
    in_days: int | None,
    category: Category = Category.FOOD,
    at: datetime = NOW,
) -> None:
    add_item(
        conn,
        name=name,
        quantity=1,
        unit="個",
        category=category,
        expires_on=TODAY + timedelta(days=in_days) if in_days is not None else None,
        location=Location.FRIDGE if category is Category.FOOD else Location.SHELF,
        at=at,
    )


@pytest.mark.parametrize(
    ("days_left", "expected"),
    [
        (None, Urgency.NO_DATE),
        (-1, Urgency.EXPIRED),
        (0, Urgency.NEAR),
        (NEAR_DAYS, Urgency.NEAR),
        (NEAR_DAYS + 1, Urgency.LATER),
    ],
)
def test_urgency_of(days_left: int | None, expected: Urgency) -> None:
    assert urgency_of(days_left) is expected


def test_urgency_of_custom_near_days() -> None:
    assert urgency_of(5, near_days=7) is Urgency.NEAR


@pytest.mark.parametrize(
    ("days_left", "expected"), [(-2, "2日過ぎ"), (0, "今日まで"), (1, "あと1日")]
)
def test_days_label(days_left: int, expected: str) -> None:
    assert days_label(days_left) == expected


def test_build_rows_keeps_order_and_marks_urgency(conn: sqlite3.Connection) -> None:
    _add(conn, "牛乳", in_days=-1)
    _add(conn, "豆腐", in_days=0)
    _add(conn, "卵", in_days=10)
    _add(conn, "パスタ", in_days=None)
    rows = build_rows(list_stock(conn), today=TODAY)
    assert [(r.item.name, r.days_left, r.urgency) for r in rows] == [
        ("牛乳", -1, Urgency.EXPIRED),
        ("豆腐", 0, Urgency.NEAR),
        ("卵", 10, Urgency.LATER),
        ("パスタ", None, Urgency.NO_DATE),
    ]


def test_row_to_json(conn: sqlite3.Connection) -> None:
    _add(conn, "豆腐", in_days=2)
    (row,) = build_rows(list_stock(conn), today=TODAY)
    assert row_to_json(row) == {
        "id": row.item.id,
        "name": "豆腐",
        "category": "food",
        "quantity": 1.0,
        "unit": "個",
        "location": "冷蔵",
        "expires_on": (TODAY + timedelta(days=2)).isoformat(),
        "days_left": 2,
        "urgency": "near",
    }


def test_row_to_json_without_date_or_location(conn: sqlite3.Connection) -> None:
    add_item(conn, name="塩", quantity=1, at=NOW)
    (row,) = build_rows(list_stock(conn), today=TODAY)
    data = row_to_json(row)
    assert data["expires_on"] is None
    assert data["location"] is None
    assert data["urgency"] == "no_date"


def test_stock_page_groups_and_highlights(conn: sqlite3.Connection) -> None:
    _add(conn, "牛乳", in_days=-1)
    _add(conn, "豆腐", in_days=1)
    _add(conn, "卵", in_days=10)
    _add(conn, "ゴミ袋", in_days=None, category=Category.CONSUMABLE)
    html = render_stock_page(build_rows(list_stock(conn), today=TODAY), today=TODAY)

    assert "今日 12/12（土）" in html
    assert '<span class="badge expired">期限切れ 1</span>' in html
    assert f'<span class="badge near">{NEAR_DAYS}日以内 1</span>' in html
    # 区分の見出しが期限切れ → 近い → それ以降 → 期限なしの順に並ぶ
    headings = [
        "期限切れ<small>",
        f"{NEAR_DAYS}日以内<small>",
        "それ以降<small>",
        "期限なし<small>",
    ]
    positions = [html.index(h) for h in headings]
    assert positions == sorted(positions)
    assert '<li class="item expired"><span class="name">牛乳</span>' in html
    assert "1日過ぎ" in html
    assert '<li class="item near"><span class="name">豆腐</span>' in html
    assert "1個・日用品棚・日用品" in html
    assert '<a href="/" aria-current="page">すべて</a>' in html


def test_stock_page_when_nothing_is_near(conn: sqlite3.Connection) -> None:
    _add(conn, "卵", in_days=10)
    html = render_stock_page(build_rows(list_stock(conn), today=TODAY), today=TODAY)
    assert f"{NEAR_DAYS}日以内に期限が来るものはない" in html
    assert "期限切れ<small>" not in html


def test_stock_page_empty_with_category_tab() -> None:
    html = render_stock_page([], today=date(2026, 12, 14), category=Category.CONSUMABLE)
    assert "在庫はない" in html
    assert "今日 12/14（月）" in html
    assert '<a href="/?category=consumable" aria-current="page">日用品</a>' in html


def test_stock_page_escapes_item_names(conn: sqlite3.Connection) -> None:
    add_item(conn, name='<script>alert("x")</script>', quantity=1, unit="<b>", at=NOW)
    html = render_stock_page(build_rows(list_stock(conn), today=TODAY), today=TODAY)
    assert "<script>" not in html
    assert "&lt;script&gt;alert(&quot;x&quot;)&lt;/script&gt;" in html
    assert "1&lt;b&gt;" in html


def test_login_page() -> None:
    assert 'type="password"' in render_login_page()
    assert "合言葉が違う" not in render_login_page()
    assert "合言葉が違う" in render_login_page(failed=True)
