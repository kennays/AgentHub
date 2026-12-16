"""Minimal background job runner for long operations (e.g. full re-index).

Jobs run on daemon threads, publish `job.updated` events over SSE and can be polled via
`GET /api/jobs/{id}`. Submitting a job of a kind that is already running returns the running
job instead of starting a duplicate.
"""

from __future__ import annotations

import logging
import threading
import uuid
from collections import OrderedDict
from collections.abc import Callable
from typing import Any, Literal

from pydantic import BaseModel

from app.application.audit import bind_origin, current_origin
from app.core.logging_system import bind_trace_id, get_logger, log_event
from app.core.timeutil import utc_now_iso
from app.infra.event_broker import RealtimeEventBroker

_logger = get_logger("jobs")

JobStatus = Literal["queued", "running", "succeeded", "failed"]


class JobInfo(BaseModel):
    id: str
    kind: str
    status: JobStatus = "queued"
    created_at: str
    started_at: str | None = None
    finished_at: str | None = None
    result: Any = None
    error: str | None = None

    @property
    def done(self) -> bool:
        return self.status in ("succeeded", "failed")


class JobRunner:
    def __init__(self, broker: RealtimeEventBroker, *, history: int = 50) -> None:
        self._broker = broker
        self._history = history
        self._lock = threading.Lock()
        self._jobs: OrderedDict[str, JobInfo] = OrderedDict()

    def _update(self, job_id: str, **changes: Any) -> JobInfo:
        with self._lock:
            job = self._jobs[job_id].model_copy(update=changes)
            self._jobs[job_id] = job
        self._broker.publish("job.updated", job.model_dump(mode="json"))
        return job

    def submit(self, kind: str, fn: Callable[[], Any], *, dedupe: bool = True) -> JobInfo:
        with self._lock:
            if dedupe:
                for job in self._jobs.values():
                    if job.kind == kind and not job.done:
                        return job
            job = JobInfo(id=uuid.uuid4().hex[:16], kind=kind, created_at=utc_now_iso())
            self._jobs[job.id] = job
            while len(self._jobs) > self._history:
                self._jobs.popitem(last=False)
        origin = current_origin()

        def _run() -> None:
            self._update(job.id, status="running", started_at=utc_now_iso())
            with bind_trace_id(prefix="job"), bind_origin(origin):
                try:
                    result = fn()
                except Exception as exc:
                    log_event(_logger, logging.ERROR, f"后台任务失败 {kind}: {exc}", event="job.failed", exc_info=True)
                    self._update(job.id, status="failed", finished_at=utc_now_iso(), error=str(exc))
                    return
            self._update(job.id, status="succeeded", finished_at=utc_now_iso(), result=result)

        threading.Thread(target=_run, name=f"agenthub-job-{kind}", daemon=True).start()
        return job

    def get(self, job_id: str) -> JobInfo | None:
        with self._lock:
            return self._jobs.get(job_id)

    def list(self) -> list[JobInfo]:
        with self._lock:
            return list(reversed(self._jobs.values()))
