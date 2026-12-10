"""Process Tree Supervisor for co-launching Backend (Uvicorn --reload) and Frontend (Vite HMR).

Guarantees zero zombie `node.exe` / `esbuild.exe` / `python.exe` child processes on Windows & macOS
when the native window closes or PyCharm/terminal sends Stop / Ctrl+C.
"""

from __future__ import annotations

import os
import platform
import signal
import subprocess
import threading
import time
import urllib.request
from dataclasses import dataclass
from pathlib import Path


@dataclass
class ManagedProcess:
    name: str
    prefix: str
    popen: subprocess.Popen[str]


class ProcessSupervisor:
    def __init__(self) -> None:
        self._procs: list[ManagedProcess] = []
        self._lock = threading.Lock()
        self._stopping = False
        self._is_win = platform.system().lower() == "windows"

    def spawn(
        self,
        *,
        name: str,
        prefix: str,
        cmd: list[str],
        cwd: Path,
        env: dict[str, str],
    ) -> subprocess.Popen[str]:
        creationflags = subprocess.CREATE_NEW_PROCESS_GROUP if self._is_win else 0
        popen_kwargs: dict = {
            "cwd": str(cwd),
            "env": env,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.STDOUT,
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
            "bufsize": 1,
        }
        if self._is_win:
            popen_kwargs["creationflags"] = creationflags
        else:
            popen_kwargs["start_new_session"] = True

        proc = subprocess.Popen(cmd, **popen_kwargs)
        mp = ManagedProcess(name=name, prefix=prefix, popen=proc)
        with self._lock:
            self._procs.append(mp)

        t = threading.Thread(target=self._stream_logs, args=(mp,), daemon=True)
        t.start()
        return proc

    def _stream_logs(self, mp: ManagedProcess) -> None:
        stream = mp.popen.stdout
        if stream is None:
            return
        try:
            for line in stream:
                s = line.rstrip("\r\n")
                if s:
                    print(f"[{mp.prefix}] {s}", flush=True)
        except Exception:
            pass

    def wait_http_ready(self, url: str, *, label: str, timeout_sec: float = 25.0) -> None:
        deadline = time.time() + timeout_sec
        while time.time() < deadline:
            # Fail fast if any supervised process already exited abnormally
            with self._lock:
                for mp in self._procs:
                    rc = mp.popen.poll()
                    if rc is not None and rc != 0:
                        raise RuntimeError(f"{mp.name} 启动异常退出 (exit code={rc})，请查看上方日志。")
            try:
                req = urllib.request.Request(url, headers={"Accept": "*/*"})
                with urllib.request.urlopen(req, timeout=0.8) as resp:
                    if resp.status < 500:
                        print(f"[LOCAL] {label} 已就绪 -> {url}", flush=True)
                        return
            except Exception:
                time.sleep(0.18)
        raise TimeoutError(f"等待 {label} ({url}) 就绪超时 ({timeout_sec}s)")

    def shutdown_all(self) -> None:
        with self._lock:
            if self._stopping:
                return
            self._stopping = True
            targets = list(reversed(self._procs))

        for mp in targets:
            if mp.popen.poll() is not None:
                continue
            print(f"[LOCAL] 正在停止 {mp.name} (PID={mp.popen.pid}) ...", flush=True)
            if self._is_win:
                # Kill entire Windows process tree (cmd.exe -> node.exe -> esbuild.exe / uvicorn reloader -> worker)
                subprocess.run(
                    ["taskkill", "/F", "/T", "/PID", str(mp.popen.pid)],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    check=False,
                )
            else:
                try:
                    os.killpg(os.getpgid(mp.popen.pid), signal.SIGTERM)
                except OSError:
                    mp.popen.terminate()

        for mp in targets:
            try:
                mp.popen.wait(timeout=3.0)
            except Exception:
                pass
