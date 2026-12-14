"""AgentHub FastAPI Backend Entrypoint (decoupled API server + structured HTTP tracing + static hosting)."""

from __future__ import annotations

import argparse
import logging
import os
import tempfile
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncIterator

import uvicorn
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.api.routes import create_api_router
from app.core.logging_system import (
    _is_running_under_pytest,
    bind_trace_id,
    generate_trace_id,
    get_logger,
    get_trace_id,
    log_event,
    setup_logging,
)
from app.services.hub_manager import HubManager

PROJECT_ROOT = Path(__file__).resolve().parents[2]
FRONTEND_DIST_DIR = PROJECT_ROOT / "frontend" / "dist"
DATA_DIR = PROJECT_ROOT / "data"

_http_logger = get_logger("api.http")


def _resolve_default_data_dir() -> Path:
    raw = os.environ.get("AGENTHUB_DATA_DIR", "").strip()
    if not raw:
        if _is_running_under_pytest():
            return Path(tempfile.gettempdir()) / "agenthub_pytest_data"
        return DATA_DIR
    p = Path(raw).expanduser()
    return p if p.is_absolute() else (PROJECT_ROOT / p)


def _default_auto_index() -> bool:
    raw = os.environ.get("AGENTHUB_AUTO_INDEX_ON_STARTUP", "").strip().lower()
    if not raw:
        return not _is_running_under_pytest()
    return raw not in ("0", "false", "no", "off")


def _default_realtime_watch() -> bool:
    raw = os.environ.get("AGENTHUB_REALTIME_WATCH", "").strip().lower()
    if not raw:
        return not _is_running_under_pytest()
    return raw not in ("0", "false", "no", "off")


def _env_positive_int(name: str, default: int, *, minimum: int = 50, maximum: int = 60_000) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        return max(minimum, min(int(raw), maximum))
    except ValueError:
        return default


def _slow_request_threshold_ms(method: str, path: str) -> float:
    """Return per-route latency warning budget (ms) so heavy batch scans are not misclassified as warnings."""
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
) -> FastAPI:
    setup_logging(log_dir=log_dir, force_reconfigure=log_dir is not None)
    resolved_data_dir = _resolve_default_data_dir()
    hub = HubManager(db_path or (resolved_data_dir / "agenthub.sqlite"))
    should_auto_index = _default_auto_index() if auto_index_on_startup is None else auto_index_on_startup
    should_watch = _default_realtime_watch() if enable_realtime_watch is None else enable_realtime_watch
    debounce_ms = _env_positive_int("AGENTHUB_WATCH_DEBOUNCE_MS", 1200, minimum=50, maximum=30_000)
    max_wait_ms = _env_positive_int("AGENTHUB_WATCH_MAX_WAIT_MS", 5000, minimum=100, maximum=60_000)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        boot_stop = threading.Event()
        if should_watch:
            hub.start_realtime_watcher(debounce_ms=debounce_ms, max_wait_ms=max_wait_ms)
        if should_auto_index:
            warm_cache_exists = hub.db.has_any_cached_sessions()

            def _bg_index() -> None:
                # Yield CPU & SQLite bandwidth to First Paint when local cache is already populated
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

    app = FastAPI(title="AgentHub API", version="0.2.0", lifespan=lifespan)
    app.add_middleware(RequestTracingASGIMiddleware)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["X-Request-ID"],
    )

    app.state.hub = hub
    app.include_router(create_api_router(hub))

    if (FRONTEND_DIST_DIR / "assets").is_dir():
        app.mount("/assets", StaticFiles(directory=str(FRONTEND_DIST_DIR / "assets")), name="assets")

    @app.get("/")
    def root_entry():
        index_html = FRONTEND_DIST_DIR / "index.html"
        if index_html.is_file():
            return FileResponse(index_html)
        return JSONResponse(
            {
                "service": "AgentHub Backend API",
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
