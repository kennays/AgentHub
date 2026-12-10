"""Environment-agnostic toolchain & port resolution for AgentHub local launcher.

Respects whatever Python environment (`sys.executable`: Conda, venv, uv, poetry, system)
the developer activated in their terminal or configured in their IDE, and resolves `node`/`npm`
from standard system `PATH` (with optional `local/.env.local` or env-var overrides).
"""

from __future__ import annotations

import importlib.util
import os
import platform
import shutil
import socket
import sys
from dataclasses import dataclass
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
BACKEND_DIR = PROJECT_ROOT / "backend"
FRONTEND_DIR = PROJECT_ROOT / "frontend"
LOCAL_ENV_FILE = Path(__file__).resolve().parent / ".env.local"


@dataclass(frozen=True)
class LocalToolchain:
    python_exe: Path
    node_exe: str
    npm_cmd: str
    is_windows: bool


def load_local_dotenv() -> None:
    """Load optional `local/.env.local` key=value overrides without extra dependencies."""
    if not LOCAL_ENV_FILE.is_file():
        return
    for raw_line in LOCAL_ENV_FILE.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, val = line.partition("=")
        k = key.strip()
        v = val.strip().strip("\"'")
        if k and k not in os.environ and v:
            os.environ[k] = v


def maybe_reexec_configured_python() -> None:
    """Only re-exec if the developer explicitly configured `AGENTHUB_PYTHON` in `local/.env.local`."""
    load_local_dotenv()
    configured = os.environ.get("AGENTHUB_PYTHON", "").strip()
    if not configured or os.environ.get("AGENTHUB_REEXEC_DONE") == "1":
        return
    target = Path(configured).expanduser().resolve()
    if not target.is_file():
        raise RuntimeError(f"local/.env.local 中配置的 AGENTHUB_PYTHON 不存在: {target}")
    if Path(sys.executable).resolve() == target:
        return
    import subprocess

    env = dict(os.environ)
    env["AGENTHUB_REEXEC_DONE"] = "1"
    raise SystemExit(subprocess.call([str(target), *sys.argv], env=env))


def check_python_dependencies(*, require_webview: bool = False) -> None:
    """Verify required packages exist in the active `sys.executable` environment."""
    required = ["fastapi", "uvicorn", "pydantic", "tomli_w"]
    if require_webview:
        required.append("webview")
    missing = [pkg for pkg in required if importlib.util.find_spec(pkg) is None]
    if missing:
        pkg_hint = " ".join("pywebview" if m == "webview" else m for m in missing)
        raise RuntimeError(
            f"当前 Python 环境 ({sys.executable}) 缺少依赖: {', '.join(missing)}\n"
            f"请先激活你配置好的 Conda / venv 环境，或在当前环境中执行:\n"
            f"  pip install -e backend  (或 pip install {pkg_hint})"
        )


def resolve_toolchain(*, require_webview: bool = False) -> LocalToolchain:
    maybe_reexec_configured_python()
    check_python_dependencies(require_webview=require_webview)

    is_win = platform.system().lower() == "windows"
    py_exe = Path(sys.executable).resolve()

    search_path = os.environ.get("PATH", "")
    extra_node_dir = os.environ.get("AGENTHUB_NODE_DIR", "").strip()
    if extra_node_dir:
        search_path = f"{extra_node_dir}{os.pathsep}{search_path}"

    # On Windows, prefer `npm.cmd` over `npm.ps1` to avoid PowerShell ExecutionPolicy blocks
    npm_candidates = ("npm.cmd", "npm") if is_win else ("npm",)
    found_npm: str | None = None
    for cand in npm_candidates:
        found_npm = shutil.which(cand, path=search_path)
        if found_npm:
            break

    found_node = shutil.which("node.exe" if is_win else "node", path=search_path)

    if not found_npm or not found_node:
        raise RuntimeError(
            "未在系统 PATH 中找到 Node.js (`node` / `npm`)。\n"
            "请将 Node.js 加入系统 PATH，或在 `local/.env.local` 中设置 `AGENTHUB_NODE_DIR=/path/to/nodejs`。"
        )

    return LocalToolchain(
        python_exe=py_exe,
        node_exe=found_node,
        npm_cmd=found_npm,
        is_windows=is_win,
    )


def find_available_port(preferred: int, host: str = "127.0.0.1") -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind((host, preferred))
            return preferred
        except OSError:
            pass
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind((host, 0))
        return int(sock.getsockname()[1])
