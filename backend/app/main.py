"""AgentHub FastAPI Backend Entrypoint (hardened local security + structured HTTP tracing + static hosting)."""

from __future__ import annotations

import argparse
import dataclasses
import logging
import threading
import time
from collections.abc import AsyncIterator, Iterable, Sequence
from contextlib import asynccontextmanager
from pathlib import Path

import uvicorn
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app import __version__
from app.api.errors import register_error_handlers
from app.api.routes import create_api_router
from app.api.security import (
    TOKEN_HEADER,
    LocalApiSecurityASGIMiddleware,
    persist_runtime_token,
    render_bootstrapped_index_html,
)
from app.application.hub import HubManager
from app.core.logging_system import (
    bind_trace_id,
    generate_trace_id,
    get_logger,
    get_trace_id,
    log_event,
    setup_logging,
)
from app.core.settings import FRONTEND_DIST_DIR, PROJECT_ROOT, AppSettings, SecuritySettings
from app.vendors.contract import VendorPlugin

DATA_DIR = PROJECT_ROOT / "data"

_http_logger = get_logger("api.http")


def _slow_request_threshold_ms(method: str, path: str) -> float:
    """Per-route latency warning budget (ms) so heavy batch operations are not misclassified as warnings."""
    if path in ("/api/reindex", "/api/command"):
        return 120_000.0
    if path == "/api/migrate" or path.endswith("/export"):
        return 30_000.0
    if method == "GET" and path.startswith("/api/sessions/"):
        return 10_000.0
    return 3_000.0


class RequestTracingASGIMiddleware:
    """Pure ASGI request tracing & error boundary middleware (zero buffering on SSE streams)."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        path: str = scope.get("path", "")
        if path == "/api/events/stream":
            await self.app(scope, receive, send)
            return

        method: str = scope.get("method", "GET")
        query_bytes: bytes = scope.get("query_string", b"")
        query_str = query_bytes.decode("latin-1") if query_bytes else ""

        incoming_tid = ""
        for hk, hv in scope.get("headers") or []:
            if hk.lower() == b"x-request-id":
                incoming_tid = hv.decode("latin-1", errors="ignore").strip()
                break
        trace_id = incoming_tid[:40] if incoming_tid else generate_trace_id("req")
        t0 = time.perf_counter()
        status_code = 500
        response_started = False

        async def _send_wrapper(message: Message) -> None:
            nonlocal status_code, response_started
            if message["type"] == "http.response.start":
                response_started = True
                status_code = int(message.get("status", 200))
                headers = list(message.get("headers") or [])
                headers.append((b"x-request-id", trace_id.encode("latin-1")))
                message = {**message, "headers": headers}
            await send(message)

        with bind_trace_id(trace_id):
            try:
                await self.app(scope, receive, _send_wrapper)
            except Exception as exc:
                elapsed_ms = (time.perf_counter() - t0) * 1000.0
                log_event(
                    _http_logger,
                    logging.ERROR,
                    f"未捕获的 HTTP 接口异常: {method} {path} -> {exc}",
                    event="http.unhandled_exception",
                    duration_ms=elapsed_ms,
                    context={"method": method, "path": path, "query": query_str},
                    exc_info=True,
                )
                if not response_started:
                    err_resp = JSONResponse(
                        status_code=500,
                        content={"detail": f"服务器内部错误 (trace_id={trace_id})", "trace_id": trace_id},
                        headers={"X-Request-ID": trace_id},
                    )
                    await err_resp(scope, receive, send)
                    return
                raise

            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            is_static = path.startswith("/assets/")
            is_log_poll = path.startswith("/api/system/logs") and method == "GET"

            if not is_static:
                slow_budget_ms = _slow_request_threshold_ms(method, path)
                is_slow = elapsed_ms >= slow_budget_ms
                if status_code >= 500:
                    lvl = logging.ERROR
                elif status_code >= 400 or is_slow:
                    lvl = logging.WARNING
                elif is_log_poll:
                    lvl = logging.DEBUG
                else:
                    lvl = logging.INFO

                req_ctx: dict[str, object] = {
                    "method": method,
                    "path": path,
                    "status": status_code,
                }
                if query_str:
                    req_ctx["query"] = query_str
                if is_slow and status_code < 400:
                    req_ctx["slow_request"] = True
                    req_ctx["slow_threshold_ms"] = slow_budget_ms

                log_event(
                    _http_logger,
                    lvl,
                    f"{method} {path} -> {status_code}",
                    event="http.request",
                    duration_ms=elapsed_ms,
                    context=req_ctx,
                )


def create_app(
    db_path: Path | None = None,
    *,
    auto_index_on_startup: bool | None = None,
    enable_realtime_watch: bool | None = None,
    log_dir: Path | None = None,
    api_token: str | None = None,
    allowed_origins: Sequence[str] | None = None,
    plugins: Iterable[VendorPlugin] | None = None,
) -> FastAPI:
    setup_logging(log_dir=log_dir, force_reconfigure=log_dir is not None)
    env_settings = AppSettings.from_env()

    sec = SecuritySettings(
        allowed_origins=tuple(allowed_origins) if allowed_origins is not None else env_settings.security.allowed_origins,
        api_token=env_settings.security.api_token if api_token is None else api_token,
    )
    resolved_db_path = db_path or env_settings.db_path
    settings = dataclasses.replace(
        env_settings,
        data_dir=resolved_db_path.parent,
        auto_index_on_startup=(
            env_settings.auto_index_on_startup if auto_index_on_startup is None else auto_index_on_startup
        ),
        realtime_watch=env_settings.realtime_watch if enable_realtime_watch is None else enable_realtime_watch,
        security=sec,
    )

    persist_runtime_token(settings.data_dir, settings.security.api_token)
    hub = HubManager(resolved_db_path, plugins=plugins)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        boot_stop = threading.Event()
        if settings.realtime_watch:
            hub.start_realtime_watcher(
                debounce_ms=settings.watch_debounce_ms,
                max_wait_ms=settings.watch_max_wait_ms,
            )
        if settings.auto_index_on_startup:
            warm_cache_exists = hub.db.has_any_cached_sessions()

            def _bg_index() -> None:
                if warm_cache_exists and boot_stop.wait(timeout=0.75):
                    return
                with bind_trace_id(prefix="boot"):
                    try:
                        hub.reindex_all()
                    except Exception as exc:
                        log_event(
                            _http_logger,
                            logging.ERROR,
                            f"启动后台增量对账异常: {exc}",
                            event="boot.reindex_failed",
                            exc_info=True,
                        )

            threading.Thread(target=_bg_index, name="agenthub-boot-sync", daemon=True).start()
        try:
            yield
        finally:
            boot_stop.set()
            hub.stop_realtime_watcher()
            log_event(_http_logger, logging.INFO, "AgentHub FastAPI 服务正在关闭", event="server.shutdown")

    app = FastAPI(title="AgentHub API", version=__version__, lifespan=lifespan)
    register_error_handlers(app)

    # Inner -> Outer execution order: LocalApiSecurity -> CORSMiddleware -> RequestTracing
    app.add_middleware(LocalApiSecurityASGIMiddleware, security=settings.security)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(settings.security.allowed_origins),
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Content-Type", "X-Request-ID", TOKEN_HEADER],
        expose_headers=["X-Request-ID"],
    )
    app.add_middleware(RequestTracingASGIMiddleware)

    app.state.settings = settings
    app.state.api_token = settings.security.api_token
    app.state.hub = hub
    app.include_router(create_api_router(hub))

    if (FRONTEND_DIST_DIR / "assets").is_dir():
        app.mount("/assets", StaticFiles(directory=str(FRONTEND_DIST_DIR / "assets")), name="assets")

    @app.get("/")
    def root_entry():
        index_html = FRONTEND_DIST_DIR / "index.html"
        if index_html.is_file():
            return render_bootstrapped_index_html(index_html, settings.security.api_token)
        return JSONResponse(
            {
                "service": "AgentHub Backend API",
                "version": __version__,
                "status": "running",
                "trace_id": get_trace_id(),
                "hint": "Frontend dev server runs separately at http://127.0.0.1:5173 (or run `npm run build` in frontend/)",
            }
        )

    return app


_default_app: FastAPI | None = None


def get_default_app() -> FastAPI:
    """Lazily build the default FastAPI application so importing `app.main` in tests has zero side effects."""
    global _default_app
    if _default_app is None:
        _default_app = create_app()
    return _default_app


def __getattr__(name: str) -> FastAPI:
    if name == "app":
        return get_default_app()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def main() -> None:
    parser = argparse.ArgumentParser(description="AgentHub Decoupled FastAPI Backend")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    uvicorn.run(get_default_app(), host=args.host, port=args.port, log_level="info")


if __name__ == "__main__":
    main()
