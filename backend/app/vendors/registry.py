"""Runtime registry of vendor plugins (one per `HubManager`).

Registering a plugin also registers its ToolCodec in the process-wide `TOOL_CODECS`, so there
is exactly one registration path for everything a vendor contributes.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator

from app.core.errors import UnknownVendorError
from app.vendors.contract import VendorDescriptor, VendorPlugin
from app.vendors.tool_codec import TOOL_CODECS


class VendorRegistry:
    def __init__(self, plugins: Iterable[VendorPlugin] = ()) -> None:
        self._plugins: dict[str, VendorPlugin] = {}
        for p in plugins:
            self.register(p)

    def register(self, plugin: VendorPlugin) -> None:
        if not isinstance(plugin, VendorPlugin):
            raise TypeError(f"{plugin!r} is not a VendorPlugin")
        self._plugins[plugin.vendor] = plugin
        codec = getattr(plugin, "tool_codec", None)
        if codec is not None:
            TOOL_CODECS.register(plugin.vendor, codec)

    def unregister(self, vendor: str) -> None:
        self._plugins.pop(str(vendor), None)

    def get(self, vendor: str) -> VendorPlugin:
        try:
            return self._plugins[str(vendor)]
        except KeyError:
            raise UnknownVendorError(str(vendor)) from None

    def has(self, vendor: str) -> bool:
        return str(vendor) in self._plugins

    def require(self, vendors: Iterable[str]) -> list[str]:
        """Validate a list of vendor ids (raises `UnknownVendorError` for the first unknown id)."""
        out = [str(v) for v in vendors]
        for v in out:
            self.get(v)
        return out

    def vendors(self) -> list[str]:
        return list(self._plugins)

    def plugins(self) -> list[VendorPlugin]:
        return list(self._plugins.values())

    def descriptors(self) -> list[VendorDescriptor]:
        return [p.descriptor for p in self._plugins.values()]

    def resolve_targets(self, vendor: str | None) -> list[VendorPlugin]:
        """`[plugin]` for one vendor, or every plugin when `vendor` is falsy."""
        return [self.get(vendor)] if vendor else self.plugins()

    def __iter__(self) -> Iterator[VendorPlugin]:
        return iter(self.plugins())

    def __len__(self) -> int:
        return len(self._plugins)
