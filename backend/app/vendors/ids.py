"""Identifiers of the vendors that ship with AgentHub.

Only vendor packages, the built-in plugin catalogue (`app.vendors.builtin`) and tests may
reference these constants. Framework code (application / api / infra) must treat vendor ids
as opaque strings obtained from the `VendorRegistry`.
"""

from __future__ import annotations

from enum import StrEnum


class BuiltinVendor(StrEnum):
    CODEX = "codex"
    CLAUDE = "claude"
    ANTIGRAVITY = "antigravity"
