"""在庫の見せ方（期限の区分と HTML）。Web サーバーに依存しない決定的なコードだけを置く。

期限が近いかどうかの判定はここで行い、画面（``web.py``）は結果を返すだけにする（設計原則1）。
HTML に埋め込む文字列はすべて ``html.escape`` を通す。品名などは利用者や将来のエージェントが
入れるデータなので、マークアップとして解釈させない（設計原則3）。
"""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date
from enum import StrEnum
from html import escape
from typing import Any

from okura.inventory import Category, Item

NEAR_DAYS = 3
"""「期限が近い」とみなす日数。CLI の ``expiring`` の既定値と揃える。"""


class Urgency(StrEnum):
    EXPIRED = "expired"
    """期限切れ"""
    NEAR = "near"
    """今日から ``NEAR_DAYS`` 日以内（今日までを含む）"""
    LATER = "later"
    """それより先"""
    NO_DATE = "no_date"
    """期限なし"""


_SECTION_TITLES: dict[Urgency, str] = {
    Urgency.EXPIRED: "期限切れ",
    Urgency.NEAR: f"{NEAR_DAYS}日以内",
    Urgency.LATER: "それ以降",
    Urgency.NO_DATE: "期限なし",
}

_CATEGORY_TABS: tuple[tuple[Category | None, str], ...] = (
    (None, "すべて"),
    (Category.FOOD, "食材"),
    (Category.CONSUMABLE, "日用品"),
)


@dataclass(frozen=True, slots=True)
class StockRow:
    item: Item
    days_left: int | None
    """期限までの日数。0 は今日まで、負の数は期限切れ、期限なしは None。"""
    urgency: Urgency


def days_label(days_left: int) -> str:
    """期限までの日数を「あと2日」「今日まで」「1日過ぎ」の形にする。"""
    if days_left < 0:
        return f"{-days_left}日過ぎ"
    if days_left == 0:
        return "今日まで"
    return f"あと{days_left}日"


def format_quantity(item: Item) -> str:
    return f"{item.quantity:g}{item.unit}"


def urgency_of(days_left: int | None, *, near_days: int = NEAR_DAYS) -> Urgency:
    if days_left is None:
        return Urgency.NO_DATE
    if days_left < 0:
        return Urgency.EXPIRED
    if days_left <= near_days:
        return Urgency.NEAR
    return Urgency.LATER


def build_rows(items: Iterable[Item], *, today: date, near_days: int = NEAR_DAYS) -> list[StockRow]:
    """在庫に期限までの日数と区分を付ける。並びは受け取った順（``list_stock`` の期限順）のまま。"""
    rows = []
    for item in items:
        days_left = (item.expires_on - today).days if item.expires_on is not None else None
        rows.append(
            StockRow(
                item=item, days_left=days_left, urgency=urgency_of(days_left, near_days=near_days)
            )
        )
    return rows


def row_to_json(row: StockRow) -> dict[str, Any]:
    item = row.item
    return {
        "id": item.id,
        "name": item.name,
        "category": item.category.value,
        "quantity": item.quantity,
        "unit": item.unit,
        "location": item.location.value if item.location is not None else None,
        "expires_on": item.expires_on.isoformat() if item.expires_on is not None else None,
        "days_left": row.days_left,
        "urgency": row.urgency.value,
    }


# ---------------------------------------------------------------------------
# HTML
# ---------------------------------------------------------------------------

_WEEKDAYS = "月火水木金土日"


def _date_label(day: date) -> str:
    return f"{day.month}/{day.day}（{_WEEKDAYS[day.weekday()]}）"


def _page(title: str, body: str) -> str:
    # スクリプトは使わない（CSP で script-src を許していない）。スタイルは外部ファイルに置く
    return (
        "<!doctype html>\n"
        '<html lang="ja">\n<head>\n'
        '<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">\n'
        '<meta name="theme-color" content="#4d7c3a">\n'
        '<meta name="apple-mobile-web-app-capable" content="yes">\n'
        '<meta name="apple-mobile-web-app-title" content="おくら">\n'
        '<link rel="manifest" href="/manifest.webmanifest">\n'
        '<link rel="icon" href="/static/icon.svg" type="image/svg+xml">\n'
        '<link rel="stylesheet" href="/static/style.css">\n'
        f"<title>{escape(title)}</title>\n"
        "</head>\n<body>\n"
        f"{body}"
        "</body>\n</html>\n"
    )


def _tabs(selected: Category | None) -> str:
    links = []
    for category, label in _CATEGORY_TABS:
        href = "/" if category is None else f"/?category={category.value}"
        current = ' aria-current="page"' if category == selected else ""
        links.append(f'<a href="{href}"{current}>{label}</a>')
    return f'<nav class="tabs">{"".join(links)}</nav>\n'


def _summary(rows: Sequence[StockRow]) -> str:
    expired = sum(1 for row in rows if row.urgency is Urgency.EXPIRED)
    near = sum(1 for row in rows if row.urgency is Urgency.NEAR)
    if not expired and not near:
        return f'<p class="summary ok">{NEAR_DAYS}日以内に期限が来るものはない</p>\n'
    parts = []
    if expired:
        parts.append(f'<span class="badge expired">期限切れ {expired}</span>')
    if near:
        parts.append(f'<span class="badge near">{NEAR_DAYS}日以内 {near}</span>')
    return f'<p class="summary">{"".join(parts)}</p>\n'


def _row_html(row: StockRow) -> str:
    item = row.item
    meta = [escape(format_quantity(item))]
    if item.location is not None:
        meta.append(escape(item.location.value))
    if item.category is Category.CONSUMABLE:
        meta.append("日用品")
    if row.days_left is not None and item.expires_on is not None:
        exp = item.expires_on
        due = f'<span class="due">{exp.month}/{exp.day}<br>{days_label(row.days_left)}</span>'
    else:
        due = '<span class="due">—</span>'
    return (
        f'<li class="item {row.urgency.value}">'
        f'<span class="name">{escape(item.name)}</span>'
        f'<span class="meta">{"・".join(meta)}</span>'
        f"{due}</li>\n"
    )


def render_stock_page(
    rows: Sequence[StockRow], *, today: date, category: Category | None = None
) -> str:
    """在庫一覧のページ。期限切れ・期限が近いもの・それ以降・期限なしの順に区切って並べる。"""
    parts = [
        '<header class="top">\n'
        "<h1>おくらの在庫</h1>\n"
        f'<p class="today">今日 {_date_label(today)}</p>\n'
        "</header>\n",
        _tabs(category),
        "<main>\n",
        _summary(rows),
    ]
    if not rows:
        parts.append('<p class="empty">在庫はない</p>\n')
    for urgency, title in _SECTION_TITLES.items():
        section = [row for row in rows if row.urgency is urgency]
        if not section:
            continue
        parts.append(
            f'<section class="group {urgency.value}">\n'
            f"<h2>{title}<small>{len(section)}件</small></h2>\n"
            '<ul class="items">\n'
        )
        parts.extend(_row_html(row) for row in section)
        parts.append("</ul>\n</section>\n")
    parts.append("</main>\n")
    return _page("おくらの在庫", "".join(parts))


def render_login_page(*, failed: bool = False) -> str:
    error = '<p class="error" role="alert">合言葉が違う</p>\n' if failed else ""
    body = (
        '<main class="login">\n'
        "<h1>おくら</h1>\n"
        f"{error}"
        '<form method="post" action="/login">\n'
        '<label for="token">合言葉（OKURA_WEB_TOKEN）</label>\n'
        '<input id="token" name="token" type="password" autocomplete="current-password" required>\n'
        '<button type="submit">開く</button>\n'
        "</form>\n"
        "</main>\n"
    )
    return _page("おくら — ログイン", body)
