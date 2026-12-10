"""Native Windows Desktop Window Shell using pywebview (Edge WebView2).

Starts the decoupled FastAPI backend on a local background thread and hosts the
React frontend (either built `frontend/dist` or live Vite HMR `--dev-url http://127.0.0.1:5173`)
inside a native Win32 desktop window without browser chrome.
"""

from __future__ import annotations

import argparse
import logging
import socket
import time
import threading
import urllib.request
import uvicorn
import webview

from app.core.logging_system import get_logger, log_event, setup_logging
from app.main import FRONTEND_DIST_DIR, app

_desk_logger = get_logger("desktop.shell")


def _find_free_port(preferred: int = 8765) -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        if s.connect_ex(("127.0.0.1", preferred)) != 0:
            return preferred
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _wait_for_server(url: str, timeout_sec: float = 8.0) -> None:
    deadline = time.time() + timeout_sec
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=0.5):
                return
        except Exception:
            time.sleep(0.12)


def main() -> None:
    parser = argparse.ArgumentParser(description="AgentHub Native Windows Desktop Shell")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument(
        "--dev-url",
        default="",
        help="Optional separated Vite HMR URL (e.g. http://127.0.0.1:5173) for live UI development",
    )
    args = parser.parse_args()

    setup_logging()
    port = _find_free_port(args.port)
    api_base = f"http://127.0.0.1:{port}"
    log_event(
        _desk_logger,
        logging.INFO,
        f"正在启动原生桌面窗口壳 (api={api_base}, dev_url={args.dev_url or 'embedded'})",
        event="desktop.starting",
        context={"port": port, "dev_url": args.dev_url},
    )

    server_cfg = uvicorn.Config(app=app, host="127.0.0.1", port=port, log_level="warning")
    server = uvicorn.Server(server_cfg)
    srv_thread = threading.Thread(target=server.run, daemon=True)
    srv_thread.start()

    _wait_for_server(f"{api_base}/api/overview")

    target_url = args.dev_url.strip() or api_base
    if not args.dev_url and not (FRONTEND_DIST_DIR / "index.html").is_file():
        raise RuntimeError(
            f"未找到前端构建产物 {FRONTEND_DIST_DIR / 'index.html'}，请先在 frontend 目录执行 npm run build 或传入 --dev-url http://127.0.0.1:5173"
        )

    window = webview.create_window(
        title="AgentHub — 本地多 Agent 控制中心",
        url=target_url,
        width=1460,
        height=920,
        min_size=(1020, 680),
        text_select=True,
    )

    def _on_closed() -> None:
        log_event(_desk_logger, logging.INFO, "原生桌面窗口已关闭，正在停止内置服务", event="desktop.closed")
        server.should_exit = True

    window.events.closed += _on_closed
    webview.start(debug=bool(args.dev_url))


if __name__ == "__main__":
    main()
