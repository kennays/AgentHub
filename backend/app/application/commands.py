"""Serializable command bus: one dispatch path for local UI, REST scripts and (future) remote relays.

Handlers delegate to application services, whose `MutationRecorder` audits every outcome with
the origin bound here — so REST endpoints and bus commands produce identical audit entries.
"""

from __future__ import annotations

import logging
import time
import uuid
from collections.abc import Callable
from typing import Any

from pydantic import BaseModel, Field

from app.application.audit import AuditLog, bind_origin
from app.cloud.seams import CloudFeature, EntitlementProvider
from app.core.errors import AccessDeniedError, InvalidRequestError
from app.core.logging_system import get_logger, log_event
from app.core.timeutil import utc_now_iso

_cmd_logger = get_logger("command_bus")

Handler = Callable[[dict[str, Any]], Any]


class CommandEnvelope(BaseModel):
    command_id: str = Field(default_factory=lambda: uuid.uuid4().hex)
    action: str
    payload: dict[str, Any] = Field(default_factory=dict)
    origin: str = "rest_api"  # "local_ui" | "rest_api" | "remote_mobile" | "cloud_job"
    requested_at: str = Field(default_factory=utc_now_iso)


class CommandBus:
    def __init__(self, entitlements: EntitlementProvider, audit: AuditLog) -> None:
        self._entitlements = entitlements
        self._audit = audit
        self._handlers: dict[str, Handler] = {}

    def register(self, action: str, handler: Handler) -> None:
        self._handlers[action] = handler

    def actions(self) -> list[str]:
        return sorted(self._handlers)

    def dispatch(self, envelope: CommandEnvelope) -> Any:
        ctx = {"command_id": envelope.command_id, "action": envelope.action, "origin": envelope.origin}
        if envelope.origin == "remote_mobile" and not self._entitlements.has_feature(CloudFeature.REMOTE_MOBILE_DISPATCH):
            with bind_origin(envelope.origin):
                self._audit.record(envelope.action, status="blocked", command_id=envelope.command_id)
            log_event(
                _cmd_logger,
                logging.WARNING,
                f"拦截未授权的移动端远程指令: {envelope.action}",
                event="command_bus.blocked_entitlement",
                context=ctx,
            )
            raise AccessDeniedError("远程移动端操控需要启用云协同订阅权限 (REMOTE_MOBILE_DISPATCH)。")

        handler = self._handlers.get(envelope.action)
        if handler is None:
            log_event(
                _cmd_logger,
                logging.WARNING,
                f"收到未知指令动作: {envelope.action}",
                event="command_bus.unknown_action",
                context=ctx,
            )
            raise InvalidRequestError(f"未知的指令动作: {envelope.action}")

        t0 = time.perf_counter()
        with bind_origin(envelope.origin):
            result = handler(envelope.payload)
        log_event(
            _cmd_logger,
            logging.INFO,
            f"指令执行成功: {envelope.action} (origin={envelope.origin})",
            event="command_bus.executed",
            duration_ms=(time.perf_counter() - t0) * 1000.0,
            context=ctx,
        )
        return result
