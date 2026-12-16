"""Local API Security Boundary (DNS Rebinding + Cross-Origin + Token Authentication).

Defense-in-depth layers applied before any route runs:
1. Loopback `Host` allowlist (`127.0.0.1`, `localhost`, `[::1]`) — blocks DNS rebinding (`evil.com -> 127.0.0.1`).
2. `Sec-Fetch-Site: cross-site` block — blocks cross-site subresource / form requests from any website.
3. Strict `Origin` allowlist — allows only the server's own loopback origin and configured dev origins
   (e.g. `http://127.0.0.1:5173`), blocking both external websites and untrusted other-port local servers.
4. Runtime API token (`X-AgentHub-Token`):
   - Every mutating `/api/*` request (`POST`, `PUT`, `PATCH`, `DELETE`) MUST carry `X-AgentHub-Token`.
   - Read-only `/api/*` requests (`GET`, `HEAD`) accept either `X-AgentHub-Token` OR the `HttpOnly; SameSite=Strict`
     session cookie issued by `GET /` (so `<img src="/api/media/...">`, `EventSource`, and download links work natively).
   - `GET /api/health` and `OPTIONS` preflights still pass layers 1–3 without requiring the token.
"""

from __future__ import annotations

import hmac
import html
from http.cookies import SimpleCookie
from pathlib import Path

from fastapi.responses import HTMLResponse, JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from app.core.fsutil import atomic_write_text
from app.core.settings import SecuritySettings

TOKEN_HEADER = "X-AgentHub-Token"
TOKEN_HEADER_BYTES = b"x-agenthub-token"
SESSION_COOKIE_NAME = "agenthub_session"
TOKEN_FILE_NAME = ".api_token"

_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1", "[::1]"})
_SAFE_READ_METHODS = frozenset({"GET", "HEAD"})


def _extract_host_name(raw_host: str) -> str:
    host = raw_host.strip().lower()
    if not host:
        return ""
    if host.startswith("["):
        end = host.find("]")
        return host[: end + 1] if end != -1 else host
    if ":" in host:
        name, _, _ = host.rpartition(":")
        return name
    return host


def _is_allowed_host(raw_host: str, *, is_inprocess_testclient: bool = False) -> bool:
    name = _extract_host_name(raw_host)
    if name in _LOOPBACK_HOSTS:
        return True
    return name == "testserver" and is_inprocess_testclient


def _parse_session_cookie(raw_cookie: str) -> str:
    if not raw_cookie or SESSION_COOKIE_NAME not in raw_cookie:
        return ""
    jar = SimpleCookie()
    try:
        jar.load(raw_cookie)
    except Exception:
        return ""
    morsel = jar.get(SESSION_COOKIE_NAME)
    return morsel.value if morsel is not None else ""


def persist_runtime_token(data_dir: Path, token: str) -> Path | None:
    """Write active runtime token into `<data_dir>/.api_token` so local Vite dev proxy can discover it."""
    if not token:
        return None
    target = data_dir / TOKEN_FILE_NAME
    try:
        atomic_write_text(target, token + "\n")
    except OSError:
        return None
    return target


def render_bootstrapped_index_html(index_html_path: Path, api_token: str) -> HTMLResponse:
    """Serve `frontend/dist/index.html` with `<meta name="agenthub-token">` and a `SameSite=Strict` cookie."""
    raw_html = index_html_path.read_text(encoding="utf-8")
    if api_token:
        safe_tok = html.escape(api_token, quote=True)
        meta_tag = f'    <meta name="agenthub-token" content="{safe_tok}" />\n'
        if "</head>" in raw_html:
            raw_html = raw_html.replace("</head>", f"{meta_tag}  </head>", 1)
        else:
            raw_html = meta_tag + raw_html

    resp = HTMLResponse(content=raw_html, headers={"Cache-Control": "no-store"})
    if api_token:
        resp.set_cookie(
            key=SESSION_COOKIE_NAME,
            value=api_token,
            httponly=True,
            samesite="strict",
            path="/",
        )
    return resp


class LocalApiSecurityASGIMiddleware:
    """Pure ASGI local security boundary (zero stream buffering for SSE endpoints)."""

    def __init__(self, app: ASGIApp, security: SecuritySettings) -> None:
        self.app = app
        self.security = security
        self._allowed_origins = frozenset(o.strip().rstrip("/").lower() for o in security.allowed_origins if o.strip())

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        headers: dict[bytes, str] = {}
        for hk, hv in scope.get("headers") or []:
            headers[hk.lower()] = hv.decode("latin-1", errors="ignore").strip()

        raw_host = headers.get(b"host", "")
        client_addr = scope.get("client")
        is_testclient = bool(client_addr and client_addr[0] == "testclient")
        if not _is_allowed_host(raw_host, is_inprocess_testclient=is_testclient):
            resp = JSONResponse(
                status_code=403,
                content={
                    "detail": "拒绝非本机回环 Host 请求（防 DNS Rebinding 保护）",
                    "code": "invalid_host",
                },
            )
            await resp(scope, receive, send)
            return

        sec_fetch_site = headers.get(b"sec-fetch-site", "").lower()
        if sec_fetch_site == "cross-site":
            resp = JSONResponse(
                status_code=403,
                content={
                    "detail": "拒绝跨站浏览器请求（Sec-Fetch-Site: cross-site）",
                    "code": "cross_site_blocked",
                },
            )
            await resp(scope, receive, send)
            return

        raw_origin = headers.get(b"origin", "")
        if raw_origin:
            norm_origin = raw_origin.rstrip("/").lower()
            scheme = str(scope.get("scheme") or "http").lower()
            self_origin = f"{scheme}://{raw_host.lower()}"
            if norm_origin != self_origin and norm_origin not in self._allowed_origins:
                resp = JSONResponse(
                    status_code=403,
                    content={
                        "detail": f"拒绝未授权的前端来源 Origin: {raw_origin}",
                        "code": "disallowed_origin",
                    },
                )
                await resp(scope, receive, send)
                return

        path: str = scope.get("path", "")
        method: str = str(scope.get("method", "GET")).upper()

        expected_token = self.security.api_token
        if (
            expected_token
            and path.startswith("/api/")
            and path != "/api/health"
            and method != "OPTIONS"
        ):
            provided_header = headers.get(TOKEN_HEADER_BYTES, "")
            header_ok = bool(provided_header) and hmac.compare_digest(provided_header, expected_token)
            cookie_ok = False
            if not header_ok and method in _SAFE_READ_METHODS:
                cookie_val = _parse_session_cookie(headers.get(b"cookie", ""))
                cookie_ok = bool(cookie_val) and hmac.compare_digest(cookie_val, expected_token)

            if not (header_ok or cookie_ok):
                resp = JSONResponse(
                    status_code=401,
                    content={
                        "detail": "缺少或无效的本地访问凭证 (X-AgentHub-Token)",
                        "code": "unauthorized",
                    },
                )
                await resp(scope, receive, send)
                return

        await self.app(scope, receive, send)
