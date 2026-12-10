"""Local Production Preview Launcher (`python local/prod.py`).

Uses the currently active Python interpreter (`sys.executable`) and standard PATH `npm`
to build `frontend/dist` and launch the packaged native desktop window.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from local.config import BACKEND_DIR, FRONTEND_DIR, resolve_toolchain  # noqa: E402


def main() -> None:
    tc = resolve_toolchain(require_webview=True)
    env = dict(os.environ)
    node_parent = str(Path(tc.node_exe).resolve().parent)
    if node_parent not in env.get("PATH", ""):
        env["PATH"] = f"{node_parent}{os.pathsep}{env.get('PATH', '')}"

    print("[LOCAL-PROD] 正在构建前端静态资源 (vite build) ...", flush=True)
    subprocess.run([tc.npm_cmd, "run", "build"], cwd=str(FRONTEND_DIR), env=env, check=True)

    sys.path.insert(0, str(BACKEND_DIR))
    from app.desktop import main as run_desktop

    sys.argv = [sys.argv[0]]
    run_desktop()


if __name__ == "__main__":
    main()
