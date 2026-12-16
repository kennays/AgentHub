"""Export the FastAPI OpenAPI 3.1 schema to JSON so `openapi-typescript` can generate frontend contracts."""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

from app.core.logging_system import LOG_MANAGER
from app.main import create_app


def export_openapi_schema(output_path: Path) -> None:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        tmp = Path(td)
        try:
            app = create_app(
                tmp / "openapi.sqlite",
                auto_index_on_startup=False,
                enable_realtime_watch=False,
                log_dir=tmp / "logs",
                api_token="",
            )
            schema = app.openapi()
        finally:
            LOG_MANAGER.shutdown()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(schema, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


if __name__ == "__main__":
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).resolve().parents[3] / "frontend/src/api/openapi.json"
    export_openapi_schema(out)
    print(f"Exported OpenAPI schema -> {out}")
