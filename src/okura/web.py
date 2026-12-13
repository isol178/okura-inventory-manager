"""スマホから在庫を見るための Web アプリ（フェーズ1の最初の一歩: 閲覧だけ）。

自宅 Mac で動かし、Tailscale 経由（``tailscale serve``）か家の LAN からスマホのブラウザで開く。
外部には公開しない（docs/concept.md §7）。そのうえでアプリ側にも簡易認証を付ける。

認証: 環境変数 ``OKURA_WEB_TOKEN`` の合言葉をログイン画面で一度入れると、合言葉から作った
セッション値を HttpOnly の Cookie に保存する。合言葉を変えると、すべての端末がログアウトになる。
"""

import asyncio
import hashlib
import hmac
import sqlite3
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from importlib import resources
from pathlib import Path
from urllib.parse import parse_qs

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

from okura import __version__, clock, db
from okura.inventory import Category, list_stock
from okura.view import (
    NEAR_DAYS,
    build_rows,
    render_login_page,
    render_stock_page,
    row_to_json,
)

TOKEN_ENV = "OKURA_WEB_TOKEN"  # noqa: S105 環境変数の名前で、合言葉そのものではない
MIN_TOKEN_LENGTH = 16
SESSION_COOKIE = "okura_session"
_SESSION_MAX_AGE = 60 * 60 * 24 * 180  # 180日。スマホで毎回入れ直さずに済むようにする
_MAX_LOGIN_BODY = 4096
_sleep = asyncio.sleep  # テストで差し替える

# スクリプトは使わない。外部の読み込みも許さない
_CSP = (
    "default-src 'none'; style-src 'self'; img-src 'self'; manifest-src 'self'; "
    "form-action 'self'; base-uri 'none'; frame-ancestors 'none'"
)
_SECURITY_HEADERS = {
    "Content-Security-Policy": _CSP,
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "DENY",
}

_STATIC_FILES: dict[str, str] = {
    "style.css": "text/css; charset=utf-8",
    "icon.svg": "image/svg+xml",
}


class TokenError(ValueError):
    """合言葉が未設定か短すぎるとき。メッセージはそのまま利用者に見せる。"""


def check_token(token: str | None) -> str:
    """合言葉が使える長さかを確かめて返す。"""
    if not token:
        msg = (
            f"環境変数 {TOKEN_ENV} に合言葉を設定すること"
            "（例: export OKURA_WEB_TOKEN=$(openssl rand -base64 24)）"
        )
        raise TokenError(msg)
    if len(token) < MIN_TOKEN_LENGTH:
        msg = f"{TOKEN_ENV} は {MIN_TOKEN_LENGTH} 文字以上にすること"
        raise TokenError(msg)
    return token


def session_value(token: str) -> str:
    """Cookie に入れる値。合言葉そのものは Cookie に置かない。"""
    return hmac.new(token.encode(), b"okura-web-session-v1", hashlib.sha256).hexdigest()


def _static(name: str) -> bytes:
    return resources.files("okura").joinpath("static", name).read_bytes()


def create_app(
    *,
    token: str,
    db_path: Path | None = None,
    login_delay: float = 1.0,
) -> FastAPI:
    """Web アプリを作る。

    ``db_path`` を省くと CLI と同じ DB（``OKURA_DB`` か既定の場所）を読む。
    ``login_delay`` は合言葉を間違えたときに待つ秒数（総当たりを遅らせる）。
    """
    expected_session = session_value(check_token(token))
    app = FastAPI(
        title="おくら", version=__version__, docs_url=None, redoc_url=None, openapi_url=None
    )

    @contextmanager
    def open_db() -> Iterator[sqlite3.Connection]:
        # sqlite3 の接続はスレッドをまたげないので、リクエストごとに同じスレッドで開いて閉じる
        conn = db.connect(db_path)
        try:
            yield conn
        finally:
            conn.close()

    def authenticated(request: Request) -> bool:
        cookie = request.cookies.get(SESSION_COOKIE, "")
        return hmac.compare_digest(cookie.encode(), expected_session.encode())

    @app.middleware("http")
    async def security_headers(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        response = await call_next(request)
        for key, value in _SECURITY_HEADERS.items():
            response.headers.setdefault(key, value)
        response.headers.setdefault("Cache-Control", "no-store")
        return response

    @app.get("/", response_class=HTMLResponse)
    def stock_page(request: Request, category: Category | None = None) -> Response:
        if not authenticated(request):
            return RedirectResponse("/login", status_code=303)
        today = clock.today()
        with open_db() as conn:
            items = list_stock(conn, category)
        rows = build_rows(items, today=today)
        return HTMLResponse(render_stock_page(rows, today=today, category=category))

    @app.get("/api/stock")
    def stock_api(request: Request, category: Category | None = None) -> Response:
        if not authenticated(request):
            return JSONResponse({"detail": "ログインが必要"}, status_code=401)
        today = clock.today()
        with open_db() as conn:
            items = list_stock(conn, category)
        rows = build_rows(items, today=today)
        return JSONResponse(
            {
                "today": today.isoformat(),
                "near_days": NEAR_DAYS,
                "items": [row_to_json(row) for row in rows],
            }
        )

    @app.get("/login", response_class=HTMLResponse)
    def login_page(request: Request) -> Response:
        if authenticated(request):
            return RedirectResponse("/", status_code=303)
        return HTMLResponse(render_login_page())

    @app.post("/login", response_class=HTMLResponse)
    async def login(request: Request) -> Response:
        # python-multipart を足さずに済むよう、application/x-www-form-urlencoded を自前で読む
        body = await request.body()
        given = ""
        if len(body) <= _MAX_LOGIN_BODY:
            try:
                values = parse_qs(body.decode("utf-8", errors="replace"), max_num_fields=4)
            except ValueError:
                values = {}
            given = values.get("token", [""])[0]
        if not hmac.compare_digest(session_value(given).encode(), expected_session.encode()):
            if login_delay > 0:
                await _sleep(login_delay)
            return HTMLResponse(render_login_page(failed=True), status_code=401)
        response = RedirectResponse("/", status_code=303)
        response.set_cookie(
            SESSION_COOKIE,
            expected_session,
            max_age=_SESSION_MAX_AGE,
            httponly=True,
            samesite="lax",
            secure=request.url.scheme == "https",
        )
        return response

    @app.get("/manifest.webmanifest")
    def manifest() -> Response:
        return Response(
            _static("manifest.webmanifest"),
            media_type="application/manifest+json",
            headers={"Cache-Control": "max-age=3600"},
        )

    @app.get("/static/{name}")
    def static(name: str) -> Response:
        media_type = _STATIC_FILES.get(name)
        if media_type is None:
            return Response(status_code=404)
        return Response(
            _static(name), media_type=media_type, headers={"Cache-Control": "max-age=3600"}
        )

    return app
