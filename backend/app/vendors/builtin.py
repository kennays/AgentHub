"""Catalogue of the vendor plugins that ship with AgentHub.

This is the ONLY framework-adjacent module that names concrete vendors. Adding a vendor means:
create `app/vendors/<name>/` with a `VendorPlugin` subclass and append it here (or register it
at runtime via `VendorRegistry.register`).
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from app.infra.platform import OSPlatform
    from app.vendors.contract import VendorPlugin
    from app.vendors.tool_codec import BaseVendorToolCodec


def builtin_plugins(platform: OSPlatform | None = None) -> list[VendorPlugin]:
    from app.vendors.antigravity import AntigravityAdapter
    from app.vendors.claude_code import ClaudeCodeAdapter
    from app.vendors.codex import CodexAdapter

    return [
        CodexAdapter(platform_adapter=platform),
        ClaudeCodeAdapter(platform_adapter=platform),
        AntigravityAdapter(platform_adapter=platform),
    ]


def builtin_tool_codecs() -> dict[str, BaseVendorToolCodec]:
    from app.vendors.antigravity.tool_codec import AntigravityToolCodec
    from app.vendors.claude_code.tool_codec import ClaudeToolCodec
    from app.vendors.codex.tool_codec import CodexToolCodec
    from app.vendors.ids import BuiltinVendor

    return {
        BuiltinVendor.CODEX.value: CodexToolCodec(),
        BuiltinVendor.CLAUDE.value: ClaudeToolCodec(),
        BuiltinVendor.ANTIGRAVITY.value: AntigravityToolCodec(),
    }
