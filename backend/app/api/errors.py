"""Centralized FastAPI domain-error mapping (`AgentHubError` -> structured JSON HTTP response).

`DomainErrorRoute` makes every `APIRouter` self-contained (even when mounted onto a bare `FastAPI()`
in unit tests), and `register_error_handlers` installs the same mapping at the application level.
"""

from __future__ import annotations

from collections.abc import Callable, Coroutine
from typing import Any

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute

from app.core.errors import AgentHubError
from app.core.logging_system import get_trace_id


def domain_error_response(exc: AgentHubError) -> JSONResponse:
    return JSONResponse(
        status_code=exc.status_code,
        content={
            "detail": exc.message,
            "code": exc.code,
            "trace_id": get_trace_id(),
        },
    )


class DomainErrorRoute(APIRoute):
    """`APIRoute` subclass that translates `AgentHubError` into HTTP responses with zero per-route boilerplate."""

    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        original_handler = super().get_route_handler()

        async def _handler(request: Request) -> Response:
            try:
                return await original_handler(request)
            except AgentHubError as exc:
                return domain_error_response(exc)

        return _handler


def register_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(AgentHubError)
    async def _handle_domain_error(_request: Request, exc: AgentHubError) -> JSONResponse:
        return domain_error_response(exc)
