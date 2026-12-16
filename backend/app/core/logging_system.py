"""Enterprise-grade Structured Logging, Secret Redaction & Diagnostics Engine for AgentHub.

Features:
1. Context-propagated `trace_id` (`contextvars`) linking HTTP requests, CommandBus actions,
   and nested CLI/Desktop vendor surface operations without manual parameter plumbing.
2. Automatic Secret & Credential Redaction (`SecretRedactionFilter`) preventing MCP API keys,
   Bearer tokens, environment secrets, or auth headers from ever leaking to disk or UI.
3. Multi-channel outputs:
   - `logs/agenthub.jsonl`: Rotating structured JSONL stream (machine-queryable, cloud-telemetry ready)
   - `logs/agenthub.log`: Rotating human-readable single-line log (5 MB x 5)
   - `logs/error.log`: Dedicated WARNING/ERROR/CRITICAL rotating log with full tracebacks (5 MB x 3)
   - Thread-safe in-memory `LogRingBuffer` (1,500 entries) for instant Desktop UI live tailing
4. 1-Click Sanitized Diagnostic ZIP Bundle exporter (`agenthub.jsonl`, `agenthub.log`, `error.log`,
   `supervisor.log`, `system_status.json`, `schema_drift.json`).
"""

from __future__ import annotations

import contextlib
import contextvars
import io
import json
import logging
import os
import re
import sys
import tempfile
import threading
import time
import traceback
import uuid
import zipfile
from collections import Counter, deque
from collections.abc import Iterator
from datetime import UTC, datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_LOG_DIR = PROJECT_ROOT / "logs"

_TRACE_ID_VAR: contextvars.ContextVar[str] = contextvars.ContextVar("agenthub_trace_id", default="")

_SENSITIVE_KEYS = frozenset(
    {
        "api_key",
        "apikey",
        "secret",
        "client_secret",
        "access_token",
        "refresh_token",
        "token",
        "auth_token",
        "password",
        "passwd",
        "pwd",
        "private_key",
        "authorization",
        "cookie",
        "set-cookie",
        "x-api-key",
        "env",
        "headers",
        "http_headers",
    }
)

_SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\b(Bearer\s+)[A-Za-z0-9._\-~+/]+=*", re.IGNORECASE), r"\1***REDACTED***"),
    (re.compile(r"\b(sk-(?:ant-|proj-|live-|test-)?)[A-Za-z0-9_\-]{10,}\b"), r"\1***REDACTED***"),
    (re.compile(r"\b(AIza)[0-9A-Za-z_\-]{20,}\b"), r"\1***REDACTED***"),
    (re.compile(r"\b(gh[pousr]_)[A-Za-z0-9_]{16,}\b"), r"\1***REDACTED***"),
    (re.compile(r"\b(xox[baprs]-)[A-Za-z0-9\-]{12,}\b"), r"\1***REDACTED***"),
    (
        re.compile(
            r'((?:api[_-]?key|secret|token|password|authorization)\s*[:=]\s*["\']?)([^"\'\s,;}{]{6,})',
            re.IGNORECASE,
        ),
        r"\1***REDACTED***",
    ),
)

def _env_bool(name: str, default: bool = True) -> bool:
    raw = os.environ.get(name, "").strip().lower()
    if not raw:
        return default
    return raw not in ("0", "false", "no", "off")


def _env_int(name: str, default: int, *, minimum: int = 1, maximum: int = 200) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        return max(minimum, min(int(raw), maximum))
    except ValueError:
        return default


def _is_running_under_pytest() -> bool:
    return (
        bool(os.environ.get("PYTEST_CURRENT_TEST"))
        or ("pytest" in sys.modules)
        or ("_pytest" in sys.modules)
    )


def _resolve_env_log_dir() -> Path:
    env_dir = os.environ.get("AGENTHUB_LOG_DIR", "").strip()
    if not env_dir:
        if _is_running_under_pytest():
            return Path(tempfile.gettempdir()) / "agenthub_pytest_logs"
        return DEFAULT_LOG_DIR
    p = Path(env_dir).expanduser()
    return p if p.is_absolute() else (PROJECT_ROOT / p)


VALID_LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR")


def generate_trace_id(prefix: str = "req") -> str:
    return f"{prefix}_{uuid.uuid4().hex[:10]}"


def get_trace_id() -> str:
    return _TRACE_ID_VAR.get()


def set_trace_id(trace_id: str) -> contextvars.Token[str]:
    return _TRACE_ID_VAR.set(trace_id)


@contextlib.contextmanager
def bind_trace_id(trace_id: str | None = None, *, prefix: str = "op") -> Iterator[str]:
    tid = (trace_id or "").strip() or generate_trace_id(prefix)
    token = _TRACE_ID_VAR.set(tid)
    try:
        yield tid
    finally:
        _TRACE_ID_VAR.reset(token)


def redact_string(text: str) -> str:
    if not text:
        return text
    out = text
    for pat, repl in _SECRET_PATTERNS:
        out = pat.sub(repl, out)
    return out


def redact_sensitive_data(value: Any, *, _depth: int = 0) -> Any:
    """Recursively mask credentials, API keys, MCP env maps, and auth headers."""
    if _depth > 8:
        return "<max_depth>"
    if isinstance(value, str):
        return redact_string(value)
    if isinstance(value, dict):
        sanitized: dict[str, Any] = {}
        for k, v in value.items():
            k_str = str(k)
            k_low = k_str.lower()
            if k_low in _SENSITIVE_KEYS or any(
                s in k_low for s in ("secret", "password", "api_key", "apikey", "token", "private_key")
            ):
                if isinstance(v, dict):
                    sanitized[k_str] = {str(sk): "***REDACTED***" for sk in v.keys()}
                else:
                    sanitized[k_str] = "***REDACTED***"
            else:
                sanitized[k_str] = redact_sensitive_data(v, _depth=_depth + 1)
        return sanitized
    if isinstance(value, (list, tuple, set)):
        return [redact_sensitive_data(item, _depth=_depth + 1) for item in list(value)[:50]]
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    return redact_string(str(value))


def _record_to_structured_dict(record: logging.LogRecord) -> dict[str, Any]:
    dt = datetime.fromtimestamp(record.created, tz=UTC)
    ts_iso = dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{int(record.msecs):03d}Z"

    raw_msg = record.getMessage()
    safe_msg = redact_string(raw_msg)
    trace_id = getattr(record, "trace_id", "") or get_trace_id()
    event = getattr(record, "event", "") or ""
    vendor = getattr(record, "vendor", "") or ""
    surface = getattr(record, "surface", "") or ""
    duration_ms = getattr(record, "duration_ms", None)
    raw_ctx = getattr(record, "context", None)
    safe_ctx = redact_sensitive_data(raw_ctx) if isinstance(raw_ctx, dict) and raw_ctx else {}

    exc_text = ""
    if record.exc_info:
        exc_text = redact_string("".join(traceback.format_exception(*record.exc_info)).strip())
    elif getattr(record, "stack_trace", ""):
        exc_text = redact_string(str(record.stack_trace))

    entry: dict[str, Any] = {
        "timestamp": ts_iso,
        "level": record.levelname,
        "logger": record.name,
        "event": event,
        "message": safe_msg,
        "trace_id": trace_id,
        "vendor": vendor,
        "surface": surface,
        "duration_ms": round(float(duration_ms), 2) if isinstance(duration_ms, (int, float)) else None,
        "module": f"{record.module}:{record.lineno}",
        "context": safe_ctx,
        "exception": exc_text or None,
    }
    return entry


class StructuredJsonlFormatter(logging.Formatter):
    """Single-line JSONL formatter for `logs/agenthub.jsonl`."""

    def format(self, record: logging.LogRecord) -> str:
        entry = _record_to_structured_dict(record)
        return json.dumps(entry, ensure_ascii=False, separators=(",", ":"))


class HumanReadableFormatter(logging.Formatter):
    """Readable aligned log line for `logs/agenthub.log`, `logs/error.log`, and console."""

    def format(self, record: logging.LogRecord) -> str:
        entry = _record_to_structured_dict(record)
        dt_local = datetime.fromtimestamp(record.created).strftime("%Y-%m-%d %H:%M:%S.") + f"{int(record.msecs):03d}"
        tags: list[str] = []
        if entry["trace_id"]:
            tags.append(entry["trace_id"])
        if entry["vendor"]:
            v_tag = f"{entry['vendor']}:{entry['surface']}" if entry["surface"] else str(entry["vendor"])
            tags.append(v_tag)
        if entry["event"]:
            tags.append(str(entry["event"]))
        tag_str = f"[{' | '.join(tags)}] " if tags else ""
        dur_str = f" ({entry['duration_ms']}ms)" if entry["duration_ms"] is not None else ""
        ctx_str = f" | ctx={json.dumps(entry['context'], ensure_ascii=False)}" if entry["context"] else ""
        line = f"{dt_local} | {record.levelname:<7} | {record.name:<28} | {tag_str}{entry['message']}{dur_str}{ctx_str}"
        if entry["exception"]:
            line += f"\n{entry['exception']}"
        return line


class MemoryRingBufferHandler(logging.Handler):
    """Thread-safe ring buffer retaining recent structured log events for live UI inspection."""

    def __init__(self, capacity: int = 1500) -> None:
        super().__init__(level=logging.DEBUG)
        self._buffer: deque[dict[str, Any]] = deque(maxlen=capacity)
        self._counts: Counter[str] = Counter()
        self._seq = 0
        self._buf_lock = threading.Lock()

    def emit(self, record: logging.LogRecord) -> None:
        try:
            entry = _record_to_structured_dict(record)
            with self._buf_lock:
                self._seq += 1
                entry["seq"] = self._seq
                self._buffer.append(entry)
                self._counts[entry["level"]] += 1
        except Exception:
            self.handleError(record)

    def clear(self) -> None:
        with self._buf_lock:
            self._buffer.clear()
            self._counts.clear()

    def counts(self) -> dict[str, int]:
        with self._buf_lock:
            return {lvl: int(self._counts.get(lvl, 0)) for lvl in VALID_LOG_LEVELS}

    def snapshot(self) -> list[dict[str, Any]]:
        with self._buf_lock:
            return list(self._buffer)


class AgentHubLogManager:
    """Centralized controller for AgentHub logging setup, runtime level changes, queries, and ZIP exports."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._initialized = False
        self.log_dir: Path = DEFAULT_LOG_DIR
        self.level_name: str = "INFO"
        self.ring_handler = MemoryRingBufferHandler(capacity=1500)
        self._managed_handlers: list[logging.Handler] = []

    def setup(
        self,
        *,
        log_dir: Path | None = None,
        level: str | None = None,
        force_reconfigure: bool = False,
    ) -> Path:
        with self._lock:
            target_dir = (log_dir or _resolve_env_log_dir()).resolve()
            env_level = (level or os.environ.get("AGENTHUB_LOG_LEVEL", "INFO")).upper().strip()
            if env_level not in VALID_LOG_LEVELS:
                env_level = "INFO"
            enable_console = _env_bool("AGENTHUB_LOG_CONSOLE", True)
            max_mb = _env_int("AGENTHUB_LOG_MAX_MB", 10, minimum=1, maximum=100)
            backup_cnt = _env_int("AGENTHUB_LOG_BACKUP_COUNT", 5, minimum=1, maximum=30)

            if self._initialized and not force_reconfigure and target_dir == self.log_dir:
                return self.log_dir

            target_dir.mkdir(parents=True, exist_ok=True)
            root_logger = logging.getLogger("agenthub")

            # Close & detach any previously attached file handlers cleanly (important on Windows!)
            for h in self._managed_handlers:
                root_logger.removeHandler(h)
                if h is not self.ring_handler:
                    with contextlib.suppress(Exception):
                        h.close()
            self._managed_handlers.clear()

            self.log_dir = target_dir
            self.level_name = env_level
            numeric_level = getattr(logging, env_level, logging.INFO)

            root_logger.setLevel(numeric_level)
            root_logger.propagate = False

            human_fmt = HumanReadableFormatter()
            jsonl_fmt = StructuredJsonlFormatter()

            # 1. In-memory ring buffer
            self.ring_handler.setLevel(numeric_level)
            root_logger.addHandler(self.ring_handler)
            self._managed_handlers.append(self.ring_handler)

            # 2. Optional Console stream handler
            if enable_console:
                console_h = logging.StreamHandler(sys.stdout)
                console_h.setLevel(numeric_level)
                console_h.setFormatter(human_fmt)
                root_logger.addHandler(console_h)
                self._managed_handlers.append(console_h)

            # 3. Rotating structured JSONL file (`agenthub.jsonl`)
            jsonl_h = RotatingFileHandler(
                target_dir / "agenthub.jsonl",
                maxBytes=max_mb * 1024 * 1024,
                backupCount=backup_cnt,
                encoding="utf-8",
                delay=True,
            )
            jsonl_h.setLevel(numeric_level)
            jsonl_h.setFormatter(jsonl_fmt)
            root_logger.addHandler(jsonl_h)
            self._managed_handlers.append(jsonl_h)

            # 4. Rotating human-readable app log (`agenthub.log`)
            app_h = RotatingFileHandler(
                target_dir / "agenthub.log",
                maxBytes=max(1, max_mb // 2) * 1024 * 1024,
                backupCount=backup_cnt,
                encoding="utf-8",
                delay=True,
            )
            app_h.setLevel(numeric_level)
            app_h.setFormatter(human_fmt)
            root_logger.addHandler(app_h)
            self._managed_handlers.append(app_h)

            # 5. Rotating dedicated warning/error log (`error.log`)
            err_h = RotatingFileHandler(
                target_dir / "error.log",
                maxBytes=max(1, max_mb // 2) * 1024 * 1024,
                backupCount=min(backup_cnt, 5),
                encoding="utf-8",
                delay=True,
            )
            err_h.setLevel(logging.WARNING)
            err_h.setFormatter(human_fmt)
            root_logger.addHandler(err_h)
            self._managed_handlers.append(err_h)

            self._initialized = True

        log_event(
            logging.getLogger("agenthub.core.logging"),
            logging.INFO,
            f"AgentHub 日志体系已初始化 (level={self.level_name}, dir={self.log_dir})",
            event="logging.initialized",
            context={"log_dir": str(self.log_dir), "level": self.level_name},
        )
        return self.log_dir

    def shutdown(self) -> None:
        """Close and detach managed file handlers (used on shutdown and pytest teardown)."""
        with self._lock:
            root_logger = logging.getLogger("agenthub")
            for h in self._managed_handlers:
                root_logger.removeHandler(h)
                if h is not self.ring_handler:
                    with contextlib.suppress(Exception):
                        h.close()
            self._managed_handlers.clear()
            self._initialized = False

    def set_level(self, level_name: str) -> str:
        norm = level_name.upper().strip()
        if norm not in VALID_LOG_LEVELS:
            raise ValueError(f"不支持的日志级别: {level_name}，可选值为 {', '.join(VALID_LOG_LEVELS)}")
        numeric = getattr(logging, norm)
        with self._lock:
            self.level_name = norm
            root_logger = logging.getLogger("agenthub")
            root_logger.setLevel(numeric)
            for h in self._managed_handlers:
                # Keep error.log pinned at WARNING+
                if isinstance(h, RotatingFileHandler) and Path(h.baseFilename).name == "error.log":
                    h.setLevel(logging.WARNING)
                else:
                    h.setLevel(numeric)
        log_event(
            logging.getLogger("agenthub.core.logging"),
            logging.INFO,
            f"运行期日志级别已动态切换为 {norm}",
            event="logging.level_changed",
            context={"level": norm},
        )
        return norm

    def get_stats(self) -> dict[str, Any]:
        files_info: list[dict[str, Any]] = []
        if self.log_dir.is_dir():
            for p in sorted(self.log_dir.iterdir()):
                if p.is_file():
                    st = p.stat()
                    files_info.append(
                        {
                            "name": p.name,
                            "path": str(p),
                            "size_bytes": st.st_size,
                            "updated_at": datetime.fromtimestamp(st.st_mtime, tz=UTC)
                            .isoformat()
                            .replace("+00:00", "Z"),
                        }
                    )
        return {
            "level": self.level_name,
            "log_dir": str(self.log_dir),
            "counts": self.ring_handler.counts(),
            "files": files_info,
        }

    def query_logs(
        self,
        *,
        level: str | None = None,
        logger_prefix: str | None = None,
        vendor: str | None = None,
        search: str | None = None,
        trace_id: str | None = None,
        limit: int = 200,
        source: str = "memory",
    ) -> list[dict[str, Any]]:
        bounded_limit = max(1, min(limit, 1000))
        if source == "file":
            entries = self._read_recent_disk_jsonl(max_lines=3000)
        else:
            entries = self.ring_handler.snapshot()

        min_level_no = getattr(logging, level.upper(), 0) if (level and level.upper() in VALID_LOG_LEVELS) else 0
        pref = (logger_prefix or "").strip().lower()
        v_filt = (vendor or "").strip().lower()
        t_filt = (trace_id or "").strip().lower()
        q_filt = (search or "").strip().lower()

        matched: list[dict[str, Any]] = []
        for item in reversed(entries):
            if min_level_no:
                lvl_no = getattr(logging, str(item.get("level") or "INFO"), logging.INFO)
                if lvl_no < min_level_no:
                    continue
            if pref and not str(item.get("logger") or "").lower().startswith(pref):
                continue
            if v_filt and v_filt != "all" and str(item.get("vendor") or "").lower() != v_filt:
                continue
            if t_filt and t_filt not in str(item.get("trace_id") or "").lower():
                continue
            if q_filt:
                haystack = " ".join(
                    [
                        str(item.get("message") or ""),
                        str(item.get("event") or ""),
                        str(item.get("logger") or ""),
                        str(item.get("trace_id") or ""),
                        json.dumps(item.get("context") or {}, ensure_ascii=False),
                        str(item.get("exception") or ""),
                    ]
                ).lower()
                if q_filt not in haystack:
                    continue
            matched.append(item)
            if len(matched) >= bounded_limit:
                break
        return matched

    def _read_recent_disk_jsonl(self, max_lines: int = 3000) -> list[dict[str, Any]]:
        jsonl_path = self.log_dir / "agenthub.jsonl"
        if not jsonl_path.is_file():
            return []
        tail: deque[str] = deque(maxlen=max_lines)
        try:
            with open(jsonl_path, encoding="utf-8", errors="replace") as fp:
                for ln in fp:
                    s = ln.strip()
                    if s:
                        tail.append(s)
        except OSError:
            return []
        parsed: list[dict[str, Any]] = []
        for idx, raw in enumerate(tail, start=1):
            try:
                obj = json.loads(raw)
                if isinstance(obj, dict):
                    obj.setdefault("seq", idx)
                    parsed.append(obj)
            except Exception:
                continue
        return parsed

    def build_diagnostic_zip(self, extra_json_files: dict[str, Any] | None = None) -> bytes:
        """Create an in-memory sanitized diagnostic ZIP bundle for bug reports & troubleshooting."""
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            if self.log_dir.is_dir():
                for lf in sorted(self.log_dir.iterdir()):
                    if lf.is_file() and lf.stat().st_size <= 25 * 1024 * 1024:
                        try:
                            raw_txt = lf.read_text(encoding="utf-8", errors="replace")
                            zf.writestr(f"logs/{lf.name}", redact_string(raw_txt))
                        except OSError:
                            continue
            zf.writestr(
                "diagnostics/log_stats.json",
                json.dumps(redact_sensitive_data(self.get_stats()), indent=2, ensure_ascii=False),
            )
            if extra_json_files:
                for fname, payload in extra_json_files.items():
                    zf.writestr(
                        f"diagnostics/{fname}",
                        json.dumps(redact_sensitive_data(payload), indent=2, ensure_ascii=False),
                    )
        return buf.getvalue()


LOG_MANAGER = AgentHubLogManager()


def setup_logging(*, log_dir: Path | None = None, level: str | None = None, force_reconfigure: bool = False) -> Path:
    return LOG_MANAGER.setup(log_dir=log_dir, level=level, force_reconfigure=force_reconfigure)


def get_logger(name: str) -> logging.Logger:
    full_name = name if name.startswith("agenthub") else f"agenthub.{name}"
    return logging.getLogger(full_name)


def log_event(
    logger: logging.Logger,
    level: int,
    message: str,
    *,
    event: str = "",
    vendor: str = "",
    surface: str = "",
    duration_ms: float | None = None,
    context: dict[str, Any] | None = None,
    exc_info: Any = False,
    stack_trace: str = "",
) -> None:
    logger.log(
        level,
        message,
        exc_info=exc_info,
        extra={
            "event": event,
            "vendor": vendor,
            "surface": surface,
            "duration_ms": duration_ms,
            "context": context or {},
            "trace_id": get_trace_id(),
            "stack_trace": stack_trace,
        },
        stacklevel=2,
    )


@contextlib.contextmanager
def timed_operation(
    logger: logging.Logger,
    operation_name: str,
    *,
    event_prefix: str,
    vendor: str = "",
    surface: str = "",
    context: dict[str, Any] | None = None,
) -> Iterator[dict[str, Any]]:
    """Context manager measuring latency and logging completion or failure with full context."""
    t0 = time.perf_counter()
    op_ctx: dict[str, Any] = dict(context or {})
    try:
        yield op_ctx
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        log_event(
            logger,
            logging.INFO,
            f"{operation_name} 完成",
            event=f"{event_prefix}.completed",
            vendor=vendor,
            surface=surface,
            duration_ms=elapsed_ms,
            context=op_ctx,
        )
    except Exception as exc:
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        op_ctx["error"] = str(exc)
        log_event(
            logger,
            logging.ERROR,
            f"{operation_name} 失败: {exc}",
            event=f"{event_prefix}.failed",
            vendor=vendor,
            surface=surface,
            duration_ms=elapsed_ms,
            context=op_ctx,
            exc_info=True,
        )
        raise
