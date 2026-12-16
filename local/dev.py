"""Unified Local Development Launcher (`python local/dev.py`).

Uses whichever Python environment (Conda, venv, uv, etc.) you run it with,
and resolves Node.js from standard PATH (or optional `local/.env.local`).
Co-launches Backend (`uvicorn --reload`) + Frontend (`vite` HMR) and mounts
the native desktop window (`pywebview`) or browser onto Vite HMR.
"""

from __future__ import annotations

import argparse
import atexit
import os
import secrets
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request
import webbrowser
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from local.config import (  # noqa: E402
    BACKEND_DIR,
    FRONTEND_DIR,
    find_available_port,
    load_local_dotenv,
    resolve_toolchain,
)
from local.process_supervisor import ProcessSupervisor  # noqa: E402


def _ensure_frontend_deps(npm_cmd: str, env: dict[str, str]) -> None:
    vite_bin = FRONTEND_DIR / "node_modules" / "vite" / "bin" / "vite.js"
    if vite_bin.is_file():
        return
    print("[LOCAL] 检测到 frontend/node_modules 缺失，正在执行 npm install ...", flush=True)
    subprocess.run([npm_cmd, "install", "--no-audit", "--no-fund"], cwd=str(FRONTEND_DIR), env=env, check=True)


def _env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name, "").strip().lower()
    if not raw:
        return default
    return raw not in ("0", "false", "no", "off")


def main() -> None:
    load_local_dotenv()

    default_mode = os.environ.get("AGENTHUB_DEV_MODE", "desktop").strip().lower()
    if default_mode not in ("desktop", "browser", "headless"):
        default_mode = "desktop"
    env_backend_reload = _env_bool("AGENTHUB_BACKEND_RELOAD", True)
    env_devtools = _env_bool("AGENTHUB_DEVTOOLS", False)
    log_level = os.environ.get("AGENTHUB_LOG_LEVEL", "INFO").strip().upper() or "INFO"
    log_dir_disp = os.environ.get("AGENTHUB_LOG_DIR", str(_REPO_ROOT / "logs")).strip()

    parser = argparse.ArgumentParser(description="AgentHub Unified Local Dev Launcher (Backend + Frontend HMR)")
    parser.add_argument(
        "--mode",
        choices=["desktop", "browser", "headless"],
        default=default_mode,
        help="desktop: 原生桌面窗口(默认) | browser: 浏览器打开 | headless: 仅启动前后端热加载服务",
    )
    parser.add_argument(
        "--backend-port",
        type=int,
        default=int(os.environ.get("AGENTHUB_BACKEND_PORT", "8765")),
    )
    parser.add_argument(
        "--frontend-port",
        type=int,
        default=int(os.environ.get("AGENTHUB_FRONTEND_PORT", "5173")),
    )
    parser.add_argument("--no-backend-reload", action="store_true", help="Disable uvicorn --reload")
    parser.add_argument("--devtools", action="store_true", help="Open WebView DevTools inspector on startup")
    parser.add_argument("--smoke-test", action="store_true", help="Verify dual hot-reload startup & proxy, then exit")
    args = parser.parse_args()

    use_backend_reload = env_backend_reload and not args.no_backend_reload
    use_devtools = env_devtools or args.devtools

    need_webview = args.mode == "desktop" and not args.smoke_test
    tc = resolve_toolchain(require_webview=need_webview)

    backend_port = find_available_port(args.backend_port)
    frontend_port = find_available_port(args.frontend_port)

    api_origin = f"http://127.0.0.1:{backend_port}"
    vite_origin = f"http://127.0.0.1:{frontend_port}"

    shared_env = dict(os.environ)
    shared_env["PYTHONPATH"] = str(BACKEND_DIR)
    shared_env["PYTHONUNBUFFERED"] = "1"
    api_token = shared_env.get("AGENTHUB_API_TOKEN", "").strip() or secrets.token_urlsafe(24)
    shared_env["AGENTHUB_API_TOKEN"] = api_token
    shared_env["AGENTHUB_ALLOWED_ORIGINS"] = f"{vite_origin},http://localhost:{frontend_port}"
    node_parent = str(Path(tc.node_exe).resolve().parent)
    if node_parent not in shared_env.get("PATH", ""):
        shared_env["PATH"] = f"{node_parent}{os.pathsep}{shared_env.get('PATH', '')}"

    _ensure_frontend_deps(tc.npm_cmd, shared_env)

    supervisor = ProcessSupervisor()
    atexit.register(supervisor.shutdown_all)

    def _sig_handler(_signum: int, _frame: object) -> None:
        supervisor.shutdown_all()
        raise SystemExit(0)

    signal.signal(signal.SIGINT, _sig_handler)
    signal.signal(signal.SIGTERM, _sig_handler)

    print("============================================================", flush=True)
    print(" AgentHub Local Dev Supervisor (前后端联动双热加载模式)", flush=True)
    print(f" Python Env   : {tc.python_exe}", flush=True)
    print(f" Node.js      : {tc.node_exe}", flush=True)
    print(f" Backend API  : {api_origin}  (FastAPI hot-reload={'ON' if use_backend_reload else 'OFF'})", flush=True)
    print(f" Frontend HMR : {vite_origin}  (Vite React Fast Refresh ON)", flush=True)
    print(f" Logging      : level={log_level}  dir={log_dir_disp}", flush=True)
    print("============================================================", flush=True)

    try:
        uvicorn_log_lvl = log_level.lower() if log_level.lower() in ("debug", "info", "warning", "error") else "info"
        uvicorn_cmd = [
            str(tc.python_exe),
            "-m",
            "uvicorn",
            "app.main:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(backend_port),
            "--log-level",
            uvicorn_log_lvl,
        ]
        if use_backend_reload:
            uvicorn_cmd.extend(["--reload", "--reload-dir", str(BACKEND_DIR / "app")])

        supervisor.spawn(
            name="FastAPI Backend",
            prefix="BACKEND",
            cmd=uvicorn_cmd,
            cwd=BACKEND_DIR,
            env=shared_env,
        )

        vite_env = dict(shared_env)
        vite_env["VITE_PORT"] = str(frontend_port)
        vite_env["VITE_API_ORIGIN"] = api_origin

        vite_js = str(FRONTEND_DIR / "node_modules" / "vite" / "bin" / "vite.js")
        vite_cmd = [tc.node_exe, vite_js, "--host", "127.0.0.1", "--port", str(frontend_port), "--strictPort"]

        supervisor.spawn(
            name="Vite Frontend HMR",
            prefix="FRONTEND",
            cmd=vite_cmd,
            cwd=FRONTEND_DIR,
            env=vite_env,
        )

        supervisor.wait_http_ready(f"{api_origin}/api/health", label="后端 FastAPI")
        supervisor.wait_http_ready(vite_origin, label="前端 Vite HMR")

        if args.smoke_test:
            with urllib.request.urlopen(f"{vite_origin}/api/overview", timeout=3.0) as resp:
                body = resp.read().decode("utf-8")
                assert resp.status == 200 and "total_sessions" in body
            try:
                urllib.request.urlopen(f"{api_origin}/api/overview", timeout=3.0)
                raise AssertionError("Direct unauthenticated backend API request should have been rejected with 401")
            except urllib.error.HTTPError as exc:
                assert exc.code == 401, f"Expected 401 on unauthenticated request, got {exc.code}"
            with urllib.request.urlopen(f"{vite_origin}/@vite/client", timeout=3.0) as resp:
                vite_client_js = resp.read().decode("utf-8")
                assert resp.status == 200 and "createHotContext" in vite_client_js
            print("[LOCAL] SMOKE TEST PASSED!", flush=True)
            return

        if args.mode == "desktop":
            import webview

            window = webview.create_window(
                title="AgentHub (Dev · HMR 热加载已开启)",
                url=vite_origin,
                width=1460,
                height=920,
                min_size=(1020, 680),
                text_select=True,
            )
            window.events.closed += supervisor.shutdown_all
            webview.start(debug=use_devtools)
        elif args.mode == "browser":
            webbrowser.open(vite_origin)
            print(f"[LOCAL] 已在浏览器打开 {vite_origin}，按 Ctrl+C 停止前后端服务。", flush=True)
            while True:
                time.sleep(1.0)
        else:
            print(f"[LOCAL] Headless 服务运行中 ({vite_origin})，按 Ctrl+C 停止。", flush=True)
            while True:
                time.sleep(1.0)
    finally:
        supervisor.shutdown_all()


if __name__ == "__main__":
    main()
