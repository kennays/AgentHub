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
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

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


def _slow_request_threshold_ms(method: str, path: str) -> float:
    """Return per-route latency warning budget (ms) so heavy batch scans are not misclassified as warnings."""
    if path in ("/api/reindex", "/api/command"):
        return 120_000.0
    if path == "/api/migrate" or path.endswith("/export"):
        return 30_000.0
    if method == "GET" and path.startswith("/api/sessions/"):
        return 10_000.0
    return 3_000.0


def create_app(
    db_path: Path | None = None,
    *,
    auto_index_on_startup: bool | None = None,
    log_dir: Path | None = None,
) -> FastAPI:
    setup_logging(log_dir=log_dir, force_reconfigure=log_dir is not None)
    resolved_data_dir = _resolve_default_data_dir()
    hub = HubManager(db_path or (resolved_data_dir / "agenthub.sqlite"))
    should_auto_index = _default_auto_index() if auto_index_on_startup is None else auto_index_on_startup

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        if should_auto_index:
            def _bg_index() -> None:
                with bind_trace_id(prefix="boot"):
                    try:
                        hub.reindex_all()
                    except Exception as exc:
                        log_event(
                            _http_logger,
                            logging.ERROR,
                            f"启动后台全量扫描异常: {exc}",
                            event="boot.reindex_failed",
                            exc_info=True,
                        )

            threading.Thread(target=_bg_index, daemon=True).start()
        yield
        log_event(_http_logger, logging.INFO, "AgentHub FastAPI 服务正在关闭", event="server.shutdown")

    app = FastAPI(title="AgentHub API", version="0.2.0", lifespan=lifespan)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["X-Request-ID"],
    )

    @app.middleware("http")
    async def request_tracing_middleware(request: Request, call_next):
        incoming_tid = (request.headers.get("X-Request-ID") or "").strip()
        trace_id = incoming_tid[:40] if incoming_tid else generate_trace_id("req")
        t0 = time.perf_counter()
        path = request.url.path

        with bind_trace_id(trace_id):
            try:
                response = await call_next(request)
            except Exception as exc:
                elapsed_ms = (time.perf_counter() - t0) * 1000.0
                log_event(
                    _http_logger,
                    logging.ERROR,
                    f"未捕获的 HTTP 接口异常: {request.method} {path} -> {exc}",
                    event="http.unhandled_exception",
                    duration_ms=elapsed_ms,
                    context={
                        "method": request.method,
                        "path": path,
                        "query": str(request.url.query),
                    },
                    exc_info=True,
                )
                return JSONResponse(
                    status_code=500,
                    content={"detail": f"服务器内部错误 (trace_id={trace_id})", "trace_id": trace_id},
                    headers={"X-Request-ID": trace_id},
                )

            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            response.headers["X-Request-ID"] = trace_id

            # Skip static asset hits & routine log-viewer polling unless slow or error
            is_static = path.startswith("/assets/")
            is_log_poll = path.startswith("/api/system/logs") and request.method == "GET"
            status_code = response.status_code

            if not is_static:
                slow_budget_ms = _slow_request_threshold_ms(request.method, path)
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
                    "method": request.method,
                    "path": path,
                    "status": status_code,
                }
                if request.url.query:
                    req_ctx["query"] = str(request.url.query)
                if is_slow and status_code < 400:
                    req_ctx["slow_request"] = True
                    req_ctx["slow_threshold_ms"] = slow_budget_ms

                log_event(
                    _http_logger,
                    lvl,
                    f"{request.method} {path} -> {status_code}",
                    event="http.request",
                    duration_ms=elapsed_ms,
                    context=req_ctx,
                )
            return response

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
