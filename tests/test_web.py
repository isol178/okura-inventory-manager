import sqlite3
from collections.abc import Iterator
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest
import uvicorn
from fastapi.testclient import TestClient

from okura import web
from okura.cli import main
from okura.inventory import Category, Location, add_item, consume_item, list_stock
from okura.web import (
    MIN_TOKEN_LENGTH,
    SESSION_COOKIE,
    TOKEN_ENV,
    TokenError,
    check_token,
    create_app,
    session_value,
)

NOW = datetime(2026, 12, 12, 8, 30, tzinfo=ZoneInfo("Asia/Tokyo"))
TODAY = NOW.date()
TOKEN = "kitchen-secret-0123456789"  # noqa: S105 テスト用の値


@pytest.fixture
def client(db_path: Path, frozen_now: datetime) -> Iterator[TestClient]:
    app = create_app(token=TOKEN, db_path=db_path, login_delay=0)
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def logged_in(client: TestClient) -> TestClient:
    client.cookies.set(SESSION_COOKIE, session_value(TOKEN))
    return client


def _add(conn: sqlite3.Connection, name: str, in_days: int | None, **kwargs: Any) -> None:
    add_item(
        conn,
        name=name,
        quantity=1,
        unit="個",
        expires_on=TODAY + timedelta(days=in_days) if in_days is not None else None,
        at=NOW,
        **kwargs,
    )


# ---------------------------------------------------------------------------
# 合言葉
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("token", [None, ""])
def test_check_token_requires_a_value(token: str | None) -> None:
    with pytest.raises(TokenError, match=TOKEN_ENV):
        check_token(token)


def test_check_token_rejects_short_values() -> None:
    with pytest.raises(TokenError, match=f"{MIN_TOKEN_LENGTH} 文字以上"):
        check_token("x" * (MIN_TOKEN_LENGTH - 1))
    assert check_token("x" * MIN_TOKEN_LENGTH) == "x" * MIN_TOKEN_LENGTH


def test_create_app_refuses_without_token(db_path: Path) -> None:
    with pytest.raises(TokenError):
        create_app(token="", db_path=db_path)


def test_session_value_does_not_contain_token() -> None:
    value = session_value(TOKEN)
    assert TOKEN not in value
    assert value == session_value(TOKEN)
    assert value != session_value(TOKEN + "x")


# ---------------------------------------------------------------------------
# ログイン
# ---------------------------------------------------------------------------


def test_pages_require_login(client: TestClient) -> None:
    response = client.get("/", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/login"

    response = client.get("/api/stock")
    assert response.status_code == 401


def test_wrong_cookie_is_rejected(client: TestClient) -> None:
    client.cookies.set(SESSION_COOKIE, session_value("another-token-0123456789"))
    assert client.get("/", follow_redirects=False).status_code == 303


def test_login_page(client: TestClient) -> None:
    response = client.get("/login")
    assert response.status_code == 200
    assert 'type="password"' in response.text


def test_login_page_redirects_when_logged_in(logged_in: TestClient) -> None:
    response = logged_in.get("/login", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/"


def test_login_with_wrong_token(client: TestClient) -> None:
    response = client.post("/login", data={"token": "wrong"}, follow_redirects=False)
    assert response.status_code == 401
    assert "合言葉が違う" in response.text
    assert SESSION_COOKIE not in response.cookies


@pytest.mark.parametrize(
    "body",
    [b"", b"tok=" + TOKEN.encode(), b"a=1&b=2&c=3&d=4&e=5&token=x", b"token=" + b"x" * 5000],
)
def test_login_with_malformed_body(client: TestClient, body: bytes) -> None:
    response = client.post(
        "/login",
        content=body,
        headers={"content-type": "application/x-www-form-urlencoded"},
        follow_redirects=False,
    )
    assert response.status_code == 401


def test_login_sets_session_cookie(client: TestClient) -> None:
    response = client.post("/login", data={"token": TOKEN}, follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/"
    set_cookie = response.headers["set-cookie"]
    assert f"{SESSION_COOKIE}={session_value(TOKEN)}" in set_cookie
    assert "HttpOnly" in set_cookie
    assert "SameSite=lax" in set_cookie
    assert "Secure" not in set_cookie  # http では Secure を付けると Cookie が保存されない
    assert TOKEN not in set_cookie

    # ログイン後は一覧が開ける
    assert client.get("/").status_code == 200


def test_login_over_https_sets_secure_cookie(db_path: Path) -> None:
    app = create_app(token=TOKEN, db_path=db_path, login_delay=0)
    with TestClient(app, base_url="https://testserver") as https_client:
        response = https_client.post("/login", data={"token": TOKEN}, follow_redirects=False)
    assert "Secure" in response.headers["set-cookie"]


def test_login_failure_waits(db_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    waited: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        waited.append(seconds)

    monkeypatch.setattr(web, "_sleep", fake_sleep)
    app = create_app(token=TOKEN, db_path=db_path, login_delay=1.5)
    with TestClient(app) as test_client:
        test_client.post("/login", data={"token": "wrong"})
        test_client.post("/login", data={"token": TOKEN})
    assert waited == [1.5]


# ---------------------------------------------------------------------------
# 在庫一覧
# ---------------------------------------------------------------------------


def test_stock_page(logged_in: TestClient, conn: sqlite3.Connection) -> None:
    _add(conn, "牛乳", -1, location=Location.FRIDGE)
    _add(conn, "豆腐", 1, location=Location.FRIDGE)
    _add(conn, "ゴミ袋", None, category=Category.CONSUMABLE)
    response = logged_in.get("/")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    html = response.text
    assert html.index("牛乳") < html.index("豆腐") < html.index("ゴミ袋")
    assert '<li class="item expired"><span class="name">牛乳</span>' in html
    assert '<li class="item near"><span class="name">豆腐</span>' in html


def test_stock_page_filters_by_category(logged_in: TestClient, conn: sqlite3.Connection) -> None:
    _add(conn, "豆腐", 1)
    _add(conn, "ゴミ袋", None, category=Category.CONSUMABLE)
    html = logged_in.get("/", params={"category": "consumable"}).text
    assert "ゴミ袋" in html
    assert "豆腐" not in html


def test_stock_page_rejects_unknown_category(logged_in: TestClient) -> None:
    assert logged_in.get("/", params={"category": "toys"}).status_code == 422


def test_stock_page_reflects_used_up_items(logged_in: TestClient, conn: sqlite3.Connection) -> None:
    _add(conn, "豆腐", 1)
    (item,) = list_stock(conn)
    consume_item(conn, item.id, at=NOW)
    assert "在庫はない" in logged_in.get("/").text


def test_stock_api(logged_in: TestClient, conn: sqlite3.Connection) -> None:
    _add(conn, "豆腐", 0, location=Location.FRIDGE)
    _add(conn, "パスタ", None)
    response = logged_in.get("/api/stock")
    assert response.status_code == 200
    data = response.json()
    assert data["today"] == "2026-12-12"
    assert data["near_days"] == 3
    assert [(i["name"], i["days_left"], i["urgency"]) for i in data["items"]] == [
        ("豆腐", 0, "near"),
        ("パスタ", None, "no_date"),
    ]


def test_stock_api_filters_by_category(logged_in: TestClient, conn: sqlite3.Connection) -> None:
    _add(conn, "豆腐", 1)
    _add(conn, "ゴミ袋", None, category=Category.CONSUMABLE)
    data = logged_in.get("/api/stock", params={"category": "food"}).json()
    assert [i["name"] for i in data["items"]] == ["豆腐"]


# ---------------------------------------------------------------------------
# ヘッダーと静的ファイル
# ---------------------------------------------------------------------------


def test_security_headers(logged_in: TestClient) -> None:
    response = logged_in.get("/")
    assert "script-src" not in response.headers["content-security-policy"]
    assert "default-src 'none'" in response.headers["content-security-policy"]
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["x-frame-options"] == "DENY"
    assert response.headers["cache-control"] == "no-store"


def test_api_docs_are_disabled(logged_in: TestClient) -> None:
    assert logged_in.get("/docs").status_code == 404
    assert logged_in.get("/openapi.json").status_code == 404


def test_manifest_is_public(client: TestClient) -> None:
    response = client.get("/manifest.webmanifest")
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/manifest+json"
    assert response.json()["start_url"] == "/"


@pytest.mark.parametrize(
    ("name", "content_type"),
    [("style.css", "text/css; charset=utf-8"), ("icon.svg", "image/svg+xml")],
)
def test_static_files(client: TestClient, name: str, content_type: str) -> None:
    response = client.get(f"/static/{name}")
    assert response.status_code == 200
    assert response.headers["content-type"] == content_type
    assert response.headers["cache-control"] == "max-age=3600"


@pytest.mark.parametrize("name", ["manifest.webmanifest", "../web.py", "missing.css"])
def test_static_files_only_serves_known_names(client: TestClient, name: str) -> None:
    assert client.get(f"/static/{name}").status_code == 404


# ---------------------------------------------------------------------------
# okura serve
# ---------------------------------------------------------------------------


@pytest.fixture
def uvicorn_calls(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []

    def fake_run(app: object, **kwargs: Any) -> None:
        calls.append({"app": app, **kwargs})

    monkeypatch.setattr(uvicorn, "run", fake_run)
    return calls


def test_serve_requires_token(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    uvicorn_calls: list[dict[str, Any]],
) -> None:
    monkeypatch.delenv(TOKEN_ENV, raising=False)
    assert main(["serve"]) == 1
    assert TOKEN_ENV in capsys.readouterr().err
    assert uvicorn_calls == []


def test_serve_on_localhost(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    uvicorn_calls: list[dict[str, Any]],
) -> None:
    monkeypatch.setenv(TOKEN_ENV, TOKEN)
    assert main(["serve"]) == 0
    (call,) = uvicorn_calls
    assert call["host"] == "127.0.0.1"
    assert call["port"] == 8000
    assert call["proxy_headers"] is True
    out, err = capsys.readouterr()
    assert "http://127.0.0.1:8000/" in out
    assert err == ""


@pytest.mark.parametrize("host", ["0.0.0.0", "192.168.1.20", "okura.local"])  # noqa: S104
def test_serve_on_network_warns(
    host: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    uvicorn_calls: list[dict[str, Any]],
) -> None:
    monkeypatch.setenv(TOKEN_ENV, TOKEN)
    assert main(["serve", "--host", host, "--port", "8080"]) == 0
    assert uvicorn_calls[0]["host"] == host
    assert uvicorn_calls[0]["port"] == 8080
    assert "家の LAN か Tailscale" in capsys.readouterr().err


@pytest.mark.parametrize("host", ["localhost", "::1"])
def test_serve_loopback_hosts_do_not_warn(
    host: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    uvicorn_calls: list[dict[str, Any]],
) -> None:
    monkeypatch.setenv(TOKEN_ENV, TOKEN)
    assert main(["serve", "--host", host]) == 0
    assert capsys.readouterr().err == ""


@pytest.mark.parametrize("port", ["0", "70000", "http"])
def test_serve_rejects_bad_port(port: str, capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        main(["serve", "--port", port])
    assert "ポート番号" in capsys.readouterr().err
