"""AgentHub FastAPI Backend Entrypoint (decoupled API server + optional built frontend static hosting)."""

from __future__ import annotations

import argparse
import threading
from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncIterator

import uvicorn
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app.api.routes import create_api_router
from app.services.hub_manager import HubManager

PROJECT_ROOT = Path(__file__).resolve().parents[2]
FRONTEND_DIST_DIR = PROJECT_ROOT / "frontend" / "dist"
DATA_DIR = PROJECT_ROOT / "data"


def create_app(db_path: Path | None = None, *, auto_index_on_startup: bool = True) -> FastAPI:
    hub = HubManager(db_path or (DATA_DIR / "agenthub.sqlite"))

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        if auto_index_on_startup:
            threading.Thread(target=hub.reindex_all, daemon=True).start()
        yield

    app = FastAPI(title="AgentHub API", version="0.2.0", lifespan=lifespan)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_methods=["*"],
        allow_headers=["*"],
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
                "hint": "Frontend dev server runs separately at http://127.0.0.1:5173 (or run `npm run build` in frontend/)",
            }
        )

    return app


app = create_app(auto_index_on_startup=True)


def main() -> None:
    parser = argparse.ArgumentParser(description="AgentHub Decoupled FastAPI Backend")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    uvicorn.run(app, host=args.host, port=args.port, log_level="info")


if __name__ == "__main__":
    main()
