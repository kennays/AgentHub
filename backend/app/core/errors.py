"""Domain error hierarchy.

Application and vendor code raise these instead of ad-hoc `ValueError`s; the API layer maps
them to HTTP status codes in exactly one place (`app.api.errors`).
"""

from __future__ import annotations


class AgentHubError(Exception):
    """Base class for expected, user-facing failures."""

    status_code: int = 400
    code: str = "agenthub_error"

    def __init__(self, message: str, *, code: str | None = None) -> None:
        super().__init__(message)
        self.message = message
        if code:
            self.code = code


class InvalidRequestError(AgentHubError, ValueError):
    """Request violates a domain rule (maps to HTTP 400).

    Subclasses `ValueError` so legacy callers catching `ValueError` keep working.
    """

    status_code = 400
    code = "invalid_request"


class NotFoundError(AgentHubError, LookupError):
    status_code = 404
    code = "not_found"


class AccessDeniedError(AgentHubError, PermissionError):
    """Operation touches a path / capability outside the allowed boundary (maps to HTTP 403)."""

    status_code = 403
    code = "access_denied"


class ConflictError(AgentHubError):
    status_code = 409
    code = "conflict"


class UnknownVendorError(NotFoundError, KeyError):
    code = "unknown_vendor"

    def __init__(self, vendor: str) -> None:
        super().__init__(f"未注册的厂商: {vendor}")
        self.vendor = vendor

    def __str__(self) -> str:  # KeyError would otherwise repr() the message
        return self.message
