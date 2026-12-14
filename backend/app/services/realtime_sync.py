"""Real-Time File Watcher, Debounce/Throttle Coalescer, Self-Write Guard & SSE Event Broker.

Monitors local vendor directories (`~/.codex`, `~/.claude` + `~/.claude.json`, `~/.gemini`)
using `watchdog`, coalesces high-frequency streaming writes (quiet debounce + max-wait throttle),
suppresses self-triggered writes from AgentHub mutations, performs millisecond single-session /
fingerprint-incremental database updates, and broadcasts structured events over SSE.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import re
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable

from watchdog.events import FileMovedEvent, FileSystemEvent, FileSystemEventHandler
from watchdog.observers import Observer

from app.adapters.common import utc_now_iso
from app.core.logging_system import bind_trace_id, get_logger, log_event
from app.models.ir import Vendor

if TYPE_CHECKING:
    from app.services.hub_manager import HubManager

_logger = get_logger("realtime")

_UUID_RE = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")
_IGNORED_SUFFIXES = (".tmp", ".lock", "-journal", "-shm", ".dropped.jsonl", ".swp", "~", ".pyc")


def _norm_key_path(path: Path | str) -> str:
    try:
        p = Path(path).resolve()
    except OSError:
        p = Path(path)
    s = str(p).replace("\\", "/")
    return s.lower() if os.name == "nt" else s


@dataclass
class _PendingTask:
    kind: str  # "session_single" | "session_catalog" | "config"
    vendor: Vendor
    target: str  # session_id (for session_single), "" (for session_catalog), or category (for config)
    first_seen: float
    last_seen: float


class SelfWriteGuard:
    """Suppresses redundant watchdog echoes caused by AgentHub's own writes."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._suppressed_paths: dict[str, float] = {}
        self._suppressed_scopes: dict[tuple[str, str, str], float] = {}

    def suppress_path(self, path: Path | str, duration_sec: float = 2.2) -> None:
        exp = time.monotonic() + duration_sec
        key = _norm_key_path(path)
        with self._lock:
            self._suppressed_paths[key] = exp

    def suppress_scope(self, kind: str, vendor: str, target: str = "", duration_sec: float = 2.2) -> None:
        exp = time.monotonic() + duration_sec
        with self._lock:
            self._suppressed_scopes[(kind, vendor, target.lower())] = exp

    def is_path_suppressed(self, path: Path | str) -> bool:
        now = time.monotonic()
        key = _norm_key_path(path)
        with self._lock:
            self._prune_Unlocked(now)
            for p_prefix, exp in self._suppressed_paths.items():
                if exp > now and (key == p_prefix or key.startswith(p_prefix + "/")):
                    return True
            return False

    def is_scope_suppressed(self, kind: str, vendor: str, target: str = "") -> bool:
        now = time.monotonic()
        t_low = target.lower()
        with self._lock:
            self._prune_Unlocked(now)
            if self._suppressed_scopes.get((kind, vendor, t_low), 0.0) > now:
                return True
            if t_low and self._suppressed_scopes.get((kind, vendor, ""), 0.0) > now:
                return True
            return False

    def _prune_Unlocked(self, now: float) -> None:
        if len(self._suppressed_paths) > 64:
            self._suppressed_paths = {k: v for k, v in self._suppressed_paths.items() if v > now}
        if len(self._suppressed_scopes) > 64:
            self._suppressed_scopes = {k: v for k, v in self._suppressed_scopes.items() if v > now}


class RealtimeEventBroker:
    """Thread-safe pub/sub broker fanning out structured events to async SSE subscribers."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._seq = 0
        self._subscribers: list[tuple[asyncio.AbstractEventLoop, asyncio.Queue[dict[str, Any] | None]]] = []
        self._local_listeners: list[Callable[[dict[str, Any]], None]] = []

    @property
    def current_seq(self) -> int:
        with self._lock:
            return self._seq

    def subscribe_async(
        self, loop: asyncio.AbstractEventLoop
    ) -> tuple[asyncio.Queue[dict[str, Any] | None], Callable[[], None]]:
        q: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue(maxsize=256)
        entry = (loop, q)
        with self._lock:
            self._subscribers.append(entry)

        def _unsubscribe() -> None:
            with self._lock:
                with contextlib.suppress(ValueError):
                    self._subscribers.remove(entry)

        return q, _unsubscribe

    def add_listener(self, fn: Callable[[dict[str, Any]], None]) -> Callable[[], None]:
        """Synchronous listener hook (useful for unit tests and local telemetry)."""
        with self._lock:
            self._local_listeners.append(fn)

        def _remove() -> None:
            with self._lock:
                with contextlib.suppress(ValueError):
                    self._local_listeners.remove(fn)

        return _remove

    def publish(self, event_type: str, payload: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            self._seq += 1
            envelope: dict[str, Any] = {
                "seq": self._seq,
                "type": event_type,
                "timestamp": utc_now_iso(),
                "payload": payload,
            }
            subs = list(self._subscribers)
            listeners = list(self._local_listeners)

        for fn in listeners:
            with contextlib.suppress(Exception):
                fn(envelope)

        for loop, q in subs:
            if loop.is_closed():
                continue
            with contextlib.suppress(RuntimeError):
                loop.call_soon_threadsafe(self._enqueue_safe, q, envelope)

        return envelope

    @staticmethod
    def _enqueue_safe(q: asyncio.Queue[dict[str, Any] | None], item: dict[str, Any] | None) -> None:
        if q.full():
            with contextlib.suppress(asyncio.QueueEmpty):
                q.get_nowait()
        with contextlib.suppress(asyncio.QueueFull):
            q.put_nowait(item)

    def close_all_streams(self) -> None:
        """Push None sentinel to wake and terminate all open SSE HTTP generators immediately."""
        with self._lock:
            subs = list(self._subscribers)
        for loop, q in subs:
            if not loop.is_closed():
                with contextlib.suppress(RuntimeError):
                    loop.call_soon_threadsafe(self._enqueue_safe, q, None)


def classify_vendor_fs_change(
    vendor: Vendor,
    root_dir: Path,
    changed_path: Path,
    *,
    single_file_only: str = "",
) -> list[tuple[str, Vendor, str]]:
    """Map a changed file path inside a vendor root into `(kind, vendor, target)` sync tasks."""
    fname = changed_path.name
    fname_low = fname.lower()
    if any(fname_low.endswith(sfx) for sfx in _IGNORED_SUFFIXES):
        return []

    if single_file_only:
        if fname_low != single_file_only.lower():
            return []
        if vendor == Vendor.CLAUDE:
            return [
                ("config", Vendor.CLAUDE, "extensions"),
                ("config", Vendor.CLAUDE, "preferences"),
            ]
        return []

    try:
        rel_posix = changed_path.resolve().relative_to(root_dir.resolve()).as_posix()
    except Exception:
        try:
            rel_posix = changed_path.relative_to(root_dir).as_posix()
        except Exception:
            return []

    rel_low = rel_posix.lower()
    parts_orig = [p for p in rel_posix.split("/") if p]
    parts_low = [p.lower() for p in parts_orig]
    if not parts_low:
        return []

    # --- 1. Codex (`~/.codex`) ---
    if vendor == Vendor.CODEX:
        if parts_low[0] in ("log", "logs", "tmp", ".git", "node_modules", "__pycache__"):
            return []
        if parts_low[0] in ("sessions", "archived_sessions") and fname_low.endswith(".jsonl"):
            uuids = _UUID_RE.findall(changed_path.stem)
            if uuids:
                return [("session_single", Vendor.CODEX, uuids[-1])]
            return [("session_catalog", Vendor.CODEX, "")]
        if (
            rel_low == "session_index.jsonl"
            or fname_low.startswith("state_5.sqlite")
            or fname_low.startswith("thread_history_1.sqlite")
            or fname_low.startswith("codex.db")
        ):
            return [("session_catalog", Vendor.CODEX, "")]
        if rel_low == "agents.md":
            return [
                ("config", Vendor.CODEX, "memories"),
                ("config", Vendor.CODEX, "preferences"),
            ]
        if parts_low[0] == "memories" and fname_low.endswith(".md"):
            return [("config", Vendor.CODEX, "memories")]
        if parts_low[0] in ("skills", "plugins"):
            return [("config", Vendor.CODEX, "extensions")]
        if rel_low == "config.toml":
            return [
                ("config", Vendor.CODEX, "extensions"),
                ("config", Vendor.CODEX, "preferences"),
            ]
        return []

    # --- 2. Claude Code (`~/.claude`) ---
    if vendor == Vendor.CLAUDE:
        if parts_low[0] in (
            "statsig",
            "telemetry",
            "shell-snapshots",
            "todos",
            "ide",
            "debug",
            "cache",
            ".git",
            "node_modules",
        ):
            return []
        if rel_low == "claude.md":
            return [
                ("config", Vendor.CLAUDE, "memories"),
                ("config", Vendor.CLAUDE, "preferences"),
            ]
        if rel_low in ("settings.json", "settings.local.json"):
            return [
                ("config", Vendor.CLAUDE, "extensions"),
                ("config", Vendor.CLAUDE, "preferences"),
            ]
        if parts_low[0] in ("skills", "commands", "plugins"):
            return [("config", Vendor.CLAUDE, "extensions")]
        if rel_low == "history.jsonl":
            return [("session_catalog", Vendor.CLAUDE, "")]
        if parts_low[0] == "projects":
            if len(parts_low) >= 4 and parts_low[2] == "memory" and fname_low.endswith(".md"):
                return [("config", Vendor.CLAUDE, "memories")]
            if len(parts_orig) == 3 and fname_low.endswith(".jsonl"):
                return [("session_single", Vendor.CLAUDE, Path(parts_orig[2]).stem)]
            if len(parts_orig) >= 4 and parts_low[3] in ("custom-title.json", "subagents"):
                return [("session_single", Vendor.CLAUDE, parts_orig[2])]
        return []

    # --- 3. Antigravity (`~/.gemini`) ---
    if vendor == Vendor.ANTIGRAVITY:
        if parts_low[0] in (".git", "node_modules", "__pycache__", "tmp"):
            return []
        if rel_low == "gemini.md":
            return [
                ("config", Vendor.ANTIGRAVITY, "memories"),
                ("config", Vendor.ANTIGRAVITY, "preferences"),
            ]
        if parts_low[0] == "config":
            if len(parts_low) >= 2 and parts_low[1] == "rules" and fname_low.endswith(".md"):
                return [("config", Vendor.ANTIGRAVITY, "memories")]
            if len(parts_low) >= 2 and parts_low[1] in ("skills", "plugins"):
                return [("config", Vendor.ANTIGRAVITY, "extensions")]
            if fname_low.startswith("mcp") and fname_low.endswith(".json"):
                return [("config", Vendor.ANTIGRAVITY, "extensions")]
            if fname_low == "settings.json":
                return [("config", Vendor.ANTIGRAVITY, "preferences")]
            return []
        if parts_low[0] in ("antigravity", "antigravity-cli") and len(parts_orig) >= 2:
            sub_low = parts_low[1]
            if sub_low in ("browser_recordings", "code_tracker", "implicit"):
                return []
            if sub_low == "mcp_config.json":
                return [("config", Vendor.ANTIGRAVITY, "extensions")]
            if sub_low.startswith("user_settings.pb"):
                return [("config", Vendor.ANTIGRAVITY, "preferences")]
            if sub_low.startswith("conversation_summaries.db") or sub_low == "agyhub_summaries_proto.pb":
                return [("session_catalog", Vendor.ANTIGRAVITY, "")]
            if sub_low == "conversations" and len(parts_orig) >= 3:
                raw_name = parts_orig[2]
                for ext in (".db-wal", ".db"):
                    if raw_name.lower().endswith(ext):
                        cid = raw_name[: -len(ext)]
                        if cid:
                            return [("session_single", Vendor.ANTIGRAVITY, cid)]
            if sub_low == "annotations" and len(parts_orig) >= 3 and fname_low.endswith(".pbtxt"):
                return [("session_single", Vendor.ANTIGRAVITY, Path(parts_orig[2]).stem)]
            if sub_low == "brain" and len(parts_orig) >= 3:
                cid = parts_orig[2]
                if len(parts_orig) == 3 or fname_low in ("transcript.jsonl", "transcript_full.jsonl") or fname_low.endswith(
                    (".md", ".png", ".jpg", ".jpeg", ".webp")
                ):
                    return [("session_single", Vendor.ANTIGRAVITY, cid)]
        return []

    return []


class _VendorWatchHandler(FileSystemEventHandler):
    def __init__(
        self,
        watcher: "VendorDirectoryWatcher",
        vendor: Vendor,
        root_dir: Path,
        *,
        single_file_only: str = "",
    ) -> None:
        super().__init__()
        self._watcher = watcher
        self._vendor = vendor
        self._root_dir = root_dir
        self._single_file_only = single_file_only

    def on_any_event(self, event: FileSystemEvent) -> None:
        # Allow directory deletion events (e.g. `brain/<cid>` or `skills/<name>` removed), skip routine dir mtime updates
        if event.is_directory and event.event_type != "deleted":
            return
        candidate_paths: list[str] = []
        if getattr(event, "src_path", ""):
            candidate_paths.append(str(event.src_path))
        if isinstance(event, FileMovedEvent) and getattr(event, "dest_path", ""):
            candidate_paths.append(str(event.dest_path))

        for raw_p in candidate_paths:
            self._watcher.ingest_raw_fs_path(
                self._vendor,
                self._root_dir,
                Path(raw_p),
                single_file_only=self._single_file_only,
            )


class VendorDirectoryWatcher:
    """Background watchdog observer + debounced/throttled sync dispatcher."""

    def __init__(
        self,
        hub: "HubManager",
        *,
        debounce_ms: int = 1200,
        max_wait_ms: int = 5000,
    ) -> None:
        self.hub = hub
        self.debounce_sec = max(0.05, debounce_ms / 1000.0)
        self.max_wait_sec = max(self.debounce_sec, max_wait_ms / 1000.0)

        self._lock = threading.Lock()
        self._pending: dict[tuple[str, str, str], _PendingTask] = {}
        self._wake_event = threading.Event()
        self._stop_event = threading.Event()
        self._observer: Any | None = None
        self._worker_thread: threading.Thread | None = None
        self._watched_roots: list[str] = []

    @property
    def is_running(self) -> bool:
        return bool(self._worker_thread and self._worker_thread.is_alive() and not self._stop_event.is_set())

    @property
    def watched_roots(self) -> list[str]:
        return list(self._watched_roots)

    def ingest_raw_fs_path(
        self,
        vendor: Vendor,
        root_dir: Path,
        changed_path: Path,
        *,
        single_file_only: str = "",
    ) -> None:
        if self.hub.self_write_guard.is_path_suppressed(changed_path):
            return
        tasks = classify_vendor_fs_change(
            vendor,
            root_dir,
            changed_path,
            single_file_only=single_file_only,
        )
        if not tasks:
            return

        now = time.monotonic()
        enqueued = False
        with self._lock:
            for kind, v_enum, target in tasks:
                if self.hub.self_write_guard.is_scope_suppressed(kind, v_enum.value, target):
                    continue
                # If a full vendor catalog probe is already pending, skip queuing individual session probes for the same vendor
                if kind == "session_single" and ("session_catalog", v_enum.value, "") in self._pending:
                    self._pending[("session_catalog", v_enum.value, "")].last_seen = now
                    enqueued = True
                    continue
                t_key = (kind, v_enum.value, target)
                existing = self._pending.get(t_key)
                if existing is not None:
                    existing.last_seen = now
                else:
                    self._pending[t_key] = _PendingTask(
                        kind=kind,
                        vendor=v_enum,
                        target=target,
                        first_seen=now,
                        last_seen=now,
                    )
                enqueued = True
        if enqueued:
            self._wake_event.set()

    def start(self) -> None:
        if self.is_running:
            return
        self._stop_event.clear()
        observer = Observer()
        observer.daemon = True
        watched: list[str] = []

        # Collect actual configured directories from registered vendor adapters
        watch_specs: list[tuple[Vendor, Path, bool, str]] = []
        for v in self.hub.registry.vendors():
            adapter = self.hub.registry.get(v).reader
            if v == Vendor.CODEX:
                home = getattr(adapter, "home", None) or self.hub.platform.codex_home()
                watch_specs.append((Vendor.CODEX, Path(home), True, ""))
            elif v == Vendor.CLAUDE:
                home = getattr(adapter, "home", None) or self.hub.platform.claude_home()
                cjson = getattr(adapter, "claude_json", None) or self.hub.platform.claude_json_path()
                watch_specs.append((Vendor.CLAUDE, Path(home), True, ""))
                cjson_path = Path(cjson)
                if cjson_path.parent.is_dir():
                    watch_specs.append((Vendor.CLAUDE, cjson_path.parent, False, cjson_path.name))
            elif v == Vendor.ANTIGRAVITY:
                ghome = getattr(adapter, "gemini_home", None) or self.hub.platform.gemini_home()
                watch_specs.append((Vendor.ANTIGRAVITY, Path(ghome), True, ""))

        for v_enum, root_p, recursive, single_file in watch_specs:
            if not root_p.is_dir():
                continue
            try:
                handler = _VendorWatchHandler(
                    self,
                    v_enum,
                    root_p,
                    single_file_only=single_file,
                )
                observer.schedule(handler, str(root_p), recursive=recursive)
                label = str(root_p / single_file) if single_file else str(root_p)
                watched.append(f"{v_enum.value}:{label}")
            except Exception as exc:
                log_event(
                    _logger,
                    logging.WARNING,
                    f"挂载文件监听目录失败 ({v_enum.value}:{root_p}): {exc}",
                    event="realtime.watch_mount_failed",
                    vendor=v_enum.value,
                    context={"path": str(root_p), "error": str(exc)},
                )

        try:
            observer.start()
        except Exception as exc:
            log_event(
                _logger,
                logging.ERROR,
                f"启动 watchdog Observer 失败: {exc}",
                event="realtime.observer_start_failed",
                exc_info=True,
            )
            return

        self._observer = observer
        self._watched_roots = watched
        self._worker_thread = threading.Thread(
            target=self._coalesce_loop,
            name="agenthub-realtime-coalescer",
            daemon=True,
        )
        self._worker_thread.start()
        log_event(
            _logger,
            logging.INFO,
            f"实时文件监听引擎已启动 (debounce={int(self.debounce_sec * 1000)}ms, max_wait={int(self.max_wait_sec * 1000)}ms)",
            event="realtime.started",
            context={
                "watched_roots": watched,
                "debounce_ms": int(self.debounce_sec * 1000),
                "max_wait_ms": int(self.max_wait_sec * 1000),
            },
        )

    def stop(self) -> None:
        self._stop_event.set()
        self._wake_event.set()
        obs = self._observer
        self._observer = None
        if obs is not None:
            with contextlib.suppress(Exception):
                obs.stop()
            with contextlib.suppress(Exception):
                obs.join(timeout=2.0)
        wt = self._worker_thread
        self._worker_thread = None
        if wt is not None and wt.is_alive():
            with contextlib.suppress(Exception):
                wt.join(timeout=2.0)
        self.hub.event_broker.close_all_streams()

    def _coalesce_loop(self) -> None:
        while not self._stop_event.is_set():
            next_wait = self._next_sleep_interval()
            self._wake_event.wait(timeout=next_wait)
            self._wake_event.clear()
            if self._stop_event.is_set():
                break

            due_tasks = self._pop_due_tasks()
            if not due_tasks:
                continue

            with bind_trace_id(prefix="watch"):
                self._execute_batch(due_tasks)

    def _next_sleep_interval(self) -> float:
        now = time.monotonic()
        with self._lock:
            if not self._pending:
                return 1.5
            earliest_due = min(
                min(t.last_seen + self.debounce_sec, t.first_seen + self.max_wait_sec)
                for t in self._pending.values()
            )
            return max(0.03, min(1.0, earliest_due - now))

    def _pop_due_tasks(self) -> list[_PendingTask]:
        now = time.monotonic()
        due: list[_PendingTask] = []
        with self._lock:
            for key, task in list(self._pending.items()):
                if (now - task.last_seen) >= self.debounce_sec or (now - task.first_seen) >= self.max_wait_sec:
                    due.append(task)
                    del self._pending[key]
        return due

    def _execute_batch(self, tasks: list[_PendingTask]) -> None:
        catalog_vendors: set[Vendor] = set()
        single_sessions: list[tuple[Vendor, str]] = []
        config_changes: dict[Vendor, set[str]] = {}

        for t in tasks:
            if t.kind == "session_catalog":
                catalog_vendors.add(t.vendor)
            elif t.kind == "session_single":
                single_sessions.append((t.vendor, t.target))
            elif t.kind == "config" and t.target:
                config_changes.setdefault(t.vendor, set()).add(t.target)

        for v in sorted(catalog_vendors, key=lambda x: x.value):
            try:
                self.hub.sync_vendor_incremental(v)
            except Exception as exc:
                log_event(
                    _logger,
                    logging.WARNING,
                    f"增量同步厂商会话目录失败 ({v.value}): {exc}",
                    event="realtime.sync_catalog_failed",
                    vendor=v.value,
                    context={"error": str(exc)},
                )

        seen_singles: set[tuple[Vendor, str]] = set()
        for v, sid in single_sessions:
            if v in catalog_vendors or not sid or (v, sid) in seen_singles:
                continue
            seen_singles.add((v, sid))
            try:
                self.hub.sync_single_session(v, sid)
            except Exception as exc:
                log_event(
                    _logger,
                    logging.WARNING,
                    f"实时同步单条会话失败 ({v.value}:{sid[:12]}): {exc}",
                    event="realtime.sync_session_failed",
                    vendor=v.value,
                    context={"session_id": sid, "error": str(exc)},
                )

        if config_changes:
            self.hub.invalidate_asset_counts_cache()
        for v, cats in config_changes.items():
            sorted_cats = sorted(cats)
            log_event(
                _logger,
                logging.INFO,
                f"检测到 {v.value} 本地配置更新: {sorted_cats}",
                event="realtime.config_changed",
                vendor=v.value,
                context={"categories": sorted_cats},
            )
            self.hub.event_broker.publish(
                "config.changed",
                {"vendor": v.value, "categories": sorted_cats},
            )
