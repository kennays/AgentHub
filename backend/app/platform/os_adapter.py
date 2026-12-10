"""Cross-OS Platform Abstraction Layer (Windows active + macOS ready + Device Path Mapper)."""

from __future__ import annotations

import os
import platform as py_platform
import uuid
from abc import ABC, abstractmethod
from pathlib import Path


class OSPlatformAdapter(ABC):
    """Decouples OS-specific agent directories, desktop AppData paths, and shell commands."""

    os_name: str  # "windows" | "macos" | "linux"

    @abstractmethod
    def codex_home(self) -> Path: ...

    @abstractmethod
    def claude_home(self) -> Path: ...

    @abstractmethod
    def claude_json_path(self) -> Path: ...

    @abstractmethod
    def claude_desktop_dir(self) -> Path: ...

    @abstractmethod
    def gemini_home(self) -> Path: ...

    @abstractmethod
    def antigravity_desktop_dir(self) -> Path: ...

    @abstractmethod
    def build_resume_command(self, vendor: str, session_id: str, cwd: Path, title: str = "") -> str: ...


class WindowsPlatformAdapter(OSPlatformAdapter):
    os_name = "windows"

    def codex_home(self) -> Path:
        env = os.environ.get("CODEX_HOME")
        return (Path(env) if env else Path.home() / ".codex").expanduser()

    def claude_home(self) -> Path:
        env = os.environ.get("CLAUDE_CONFIG_DIR")
        return (Path(env) if env else Path.home() / ".claude").expanduser()

    def claude_json_path(self) -> Path:
        return (Path.home() / ".claude.json").expanduser()

    def claude_desktop_dir(self) -> Path:
        appdata = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
        return Path(appdata) / "Claude"

    def gemini_home(self) -> Path:
        return (Path.home() / ".gemini").expanduser()

    def antigravity_desktop_dir(self) -> Path:
        appdata = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
        return Path(appdata) / "Antigravity"

    def build_resume_command(self, vendor: str, session_id: str, cwd: Path, title: str = "") -> str:
        win_cwd = str(cwd).replace("/", "\\")
        if vendor == "claude":
            return f'cd /d "{win_cwd}" && claude --resume {session_id}'
        if vendor == "codex":
            return f'cd /d "{win_cwd}" && codex resume {session_id}'
        return f'agy --conversation {session_id}  (或在 Antigravity 桌面端打开 "{title}")'


class MacOSPlatformAdapter(OSPlatformAdapter):
    """Ready-to-use macOS adapter for future Mac desktop expansion."""

    os_name = "macos"

    def codex_home(self) -> Path:
        env = os.environ.get("CODEX_HOME")
        return (Path(env) if env else Path.home() / ".codex").expanduser()

    def claude_home(self) -> Path:
        env = os.environ.get("CLAUDE_CONFIG_DIR")
        return (Path(env) if env else Path.home() / ".claude").expanduser()

    def claude_json_path(self) -> Path:
        return (Path.home() / ".claude.json").expanduser()

    def claude_desktop_dir(self) -> Path:
        return (Path.home() / "Library" / "Application Support" / "Claude").expanduser()

    def gemini_home(self) -> Path:
        return (Path.home() / ".gemini").expanduser()

    def antigravity_desktop_dir(self) -> Path:
        return (Path.home() / "Library" / "Application Support" / "Antigravity").expanduser()

    def build_resume_command(self, vendor: str, session_id: str, cwd: Path, title: str = "") -> str:
        posix_cwd = str(cwd).replace("\\", "/")
        if vendor == "claude":
            return f"cd '{posix_cwd}' && claude --resume {session_id}"
        if vendor == "codex":
            return f"cd '{posix_cwd}' && codex resume {session_id}"
        return f'agy --conversation {session_id}  # {title}'


def get_current_platform() -> OSPlatformAdapter:
    sys_name = py_platform.system().lower()
    if sys_name == "darwin":
        return MacOSPlatformAdapter()
    return WindowsPlatformAdapter()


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
            if src and dst and norm.lower().startswith(src.lower()):
                return dst + norm[len(src) :]
        return remote_path
