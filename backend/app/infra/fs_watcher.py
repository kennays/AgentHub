"""Vendor-agnostic real-time file watcher with debounce / max-wait coalescing.

The watcher knows nothing about vendors' directory layouts: it asks each `WatchSource`
(a `VendorPlugin`) for its `watch_specs()` and lets the source classify every changed path
into `SyncTask`s. Due tasks are handed to a single `on_batch` callback (the application's
`RealtimeSyncHandler`), so infra never calls back into application services directly.
"""

from __future__ import annotations

import contextlib
import logging
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from watchdog.events import FileMovedEvent, FileSystemEvent, FileSystemEventHandler
from watchdog.observers import Observer

from app.core.logging_system import bind_trace_id, get_logger, log_event
from app.infra.self_write_guard import SelfWriteGuard
from app.vendors.contract import SyncKind, SyncTask, WatchSpec

_logger = get_logger("realtime")


class WatchSource(Protocol):
    """What the watcher needs from a vendor plugin."""

    @property
    def vendor(self) -> str: ...

    def watch_specs(self) -> list[WatchSpec]: ...

    def classify_fs_change(self, spec: WatchSpec, path: Path) -> list[SyncTask]: ...


@dataclass
class _PendingTask:
    task: SyncTask
    first_seen: float
    last_seen: float


class _Handler(FileSystemEventHandler):
    def __init__(self, watcher: VendorDirectoryWatcher, source: WatchSource, spec: WatchSpec) -> None:
        super().__init__()
        self._watcher = watcher
        self._source = source
        self._spec = spec

    def on_any_event(self, event: FileSystemEvent) -> None:
        # Directory deletions matter (e.g. a conversation folder removed); routine dir mtime updates do not
        if event.is_directory and event.event_type != "deleted":
            return
        paths: list[str] = []
        if getattr(event, "src_path", ""):
            paths.append(str(event.src_path))
        if isinstance(event, FileMovedEvent) and getattr(event, "dest_path", ""):
            paths.append(str(event.dest_path))
        for raw in paths:
            self._watcher.ingest(self._source, self._spec, Path(raw))


class VendorDirectoryWatcher:
    """Background watchdog observer + debounced / throttled sync-task dispatcher."""

    def __init__(
        self,
        sources: Callable[[], Iterable[WatchSource]],
        on_batch: Callable[[list[SyncTask]], None],
        guard: SelfWriteGuard,
        *,
        debounce_ms: int = 1200,
        max_wait_ms: int = 5000,
        on_stop: Callable[[], None] | None = None,
    ) -> None:
        self._sources = sources
        self._on_batch = on_batch
        self._guard = guard
        self._on_stop = on_stop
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

    # ------------------------------------------------------------------ ingestion

    def ingest(self, source: WatchSource, spec: WatchSpec, changed_path: Path) -> None:
        if self._guard.is_path_suppressed(changed_path):
            return
        tasks = source.classify_fs_change(spec, changed_path)
        if tasks:
            self.enqueue(tasks)

    def enqueue(self, tasks: Iterable[SyncTask]) -> None:
        now = time.monotonic()
        enqueued = False
        with self._lock:
            for task in tasks:
                if self._guard.is_scope_suppressed(task.kind, task.vendor, task.target):
                    continue
                catalog_key = (SyncKind.SESSION_CATALOG.value, task.vendor, "")
                # A pending full-catalog probe already covers individual session probes of that vendor
                if task.kind == SyncKind.SESSION_SINGLE and catalog_key in self._pending:
                    self._pending[catalog_key].last_seen = now
                    enqueued = True
                    continue
                key = (str(task.kind), task.vendor, task.target)
                existing = self._pending.get(key)
                if existing is not None:
                    existing.last_seen = now
                else:
                    self._pending[key] = _PendingTask(task=task, first_seen=now, last_seen=now)
                enqueued = True
        if enqueued:
            self._wake_event.set()

    # ------------------------------------------------------------------ lifecycle

    def start(self) -> None:
        if self.is_running:
            return
        self._stop_event.clear()
        observer = Observer()
        observer.daemon = True
        watched: list[str] = []

        for source in self._sources():
            for spec in source.watch_specs():
                if not spec.root.is_dir():
                    continue
                try:
                    observer.schedule(_Handler(self, source, spec), str(spec.root), recursive=spec.recursive)
                    watched.append(f"{source.vendor}:{spec.label}")
                except Exception as exc:
                    log_event(
                        _logger,
                        logging.WARNING,
                        f"挂载文件监听目录失败 ({source.vendor}:{spec.root}): {exc}",
                        event="realtime.watch_mount_failed",
                        vendor=source.vendor,
                        context={"path": str(spec.root), "error": str(exc)},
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
        self._worker_thread = threading.Thread(target=self._coalesce_loop, name="agenthub-realtime-coalescer", daemon=True)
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
        obs, self._observer = self._observer, None
        if obs is not None:
            with contextlib.suppress(Exception):
                obs.stop()
            with contextlib.suppress(Exception):
                obs.join(timeout=2.0)
        wt, self._worker_thread = self._worker_thread, None
        if wt is not None and wt.is_alive():
            with contextlib.suppress(Exception):
                wt.join(timeout=2.0)
        if self._on_stop is not None:
            self._on_stop()

    # ------------------------------------------------------------------ coalescing loop

    def _coalesce_loop(self) -> None:
        while not self._stop_event.is_set():
            self._wake_event.wait(timeout=self._next_sleep_interval())
            self._wake_event.clear()
            if self._stop_event.is_set():
                break
            due = self._pop_due_tasks()
            if not due:
                continue
            with bind_trace_id(prefix="watch"):
                try:
                    self._on_batch(due)
                except Exception as exc:  # never let one bad batch kill the watcher thread
                    log_event(
                        _logger,
                        logging.ERROR,
                        f"实时同步批处理异常: {exc}",
                        event="realtime.batch_failed",
                        exc_info=True,
                    )

    def _next_sleep_interval(self) -> float:
        now = time.monotonic()
        with self._lock:
            if not self._pending:
                return 1.5
            earliest_due = min(
                min(t.last_seen + self.debounce_sec, t.first_seen + self.max_wait_sec) for t in self._pending.values()
            )
            return max(0.03, min(1.0, earliest_due - now))

    def _pop_due_tasks(self) -> list[SyncTask]:
        now = time.monotonic()
        due: list[SyncTask] = []
        with self._lock:
            for key, pending in list(self._pending.items()):
                if (now - pending.last_seen) >= self.debounce_sec or (now - pending.first_seen) >= self.max_wait_sec:
                    due.append(pending.task)
                    del self._pending[key]
        return due
