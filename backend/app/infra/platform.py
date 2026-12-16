"""Vendor-agnostic OS abstraction (Windows / macOS / Linux) + multi-device workspace path mapping.

Vendor plugins derive their own default directories from these primitives; this module never
names a vendor.
"""

from __future__ import annotations

import os
import platform as py_platform
import shlex
import uuid
from abc import ABC, abstractmethod
from pathlib import Path


class OSPlatform(ABC):
    os_name: str  # "windows" | "macos" | "linux"

    def home(self) -> Path:
        return Path.home()

    def env_path(self, var: str, default: Path) -> Path:
        """`$var` if set, otherwise `default` (both `~`-expanded)."""
        raw = os.environ.get(var, "").strip()
        return (Path(raw) if raw else default).expanduser()

    @abstractmethod
    def user_app_data(self, app_name: str) -> Path:
        """Per-user application data directory for a desktop (Electron) app."""

    @abstractmethod
    def cd_and_run(self, cwd: Path, command: str) -> str:
        """Shell snippet that changes into `cwd` and runs `command`."""

    @abstractmethod
    def comment(self, text: str) -> str:
        """Trailing human hint appended to a shell command."""


class WindowsPlatform(OSPlatform):
    os_name = "windows"

    def user_app_data(self, app_name: str) -> Path:
        appdata = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
        return Path(appdata) / app_name

    def cd_and_run(self, cwd: Path, command: str) -> str:
        win_cwd = str(cwd).replace("/", "\\")
        return f'cd /d "{win_cwd}" && {command}'

    def comment(self, text: str) -> str:
        return f"  ({text})"


class MacOSPlatform(OSPlatform):
    os_name = "macos"

    def user_app_data(self, app_name: str) -> Path:
        return Path.home() / "Library" / "Application Support" / app_name

    def cd_and_run(self, cwd: Path, command: str) -> str:
        posix_cwd = str(cwd).replace("\\", "/")
        return f"cd {shlex.quote(posix_cwd)} && {command}"

    def comment(self, text: str) -> str:
        return f"  # {text}"


class LinuxPlatform(MacOSPlatform):
    os_name = "linux"

    def user_app_data(self, app_name: str) -> Path:
        base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
        return Path(base) / app_name


def get_current_platform() -> OSPlatform:
    sys_name = py_platform.system().lower()
    if sys_name == "darwin":
        return MacOSPlatform()
    if sys_name == "linux":
        return LinuxPlatform()
    return WindowsPlatform()


def get_or_create_device_id(data_dir: Path) -> str:
    """Persistent unique device identifier for multi-machine & future cloud sync."""
    data_dir.mkdir(parents=True, exist_ok=True)
    id_file = data_dir / "device_id.txt"
    if id_file.is_file():
        val = id_file.read_text(encoding="utf-8").strip()
        if val:
            return val
    host = py_platform.node() or "pc"
    new_id = f"{get_current_platform().os_name}-{host}-{uuid.uuid4().hex[:8]}"
    id_file.write_text(new_id, encoding="utf-8")
    return new_id


class WorkspacePathMapper:
    """Translates workspace roots across machines (e.g. Work Win PC <-> Laptop Win <-> Mac)."""

    def __init__(self, mappings: list[dict[str, str]] | None = None) -> None:
        # Each mapping: {"remote_prefix": "D:/UnitopAgent", "local_prefix": "C:/Work/UnitopAgent"}
        self.mappings = mappings or []

    def to_local(self, remote_path: str) -> str:
        norm = remote_path.replace("\\", "/")
        for rule in self.mappings:
            src = rule.get("remote_prefix", "").replace("\\", "/").rstrip("/")
            dst = rule.get("local_prefix", "").replace("\\", "/").rstrip("/")
            if src and dst and (norm.lower() == src.lower() or norm.lower().startswith(src.lower() + "/")):
                return dst + norm[len(src) :]
        return remote_path
