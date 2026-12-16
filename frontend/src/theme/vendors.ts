/**
 * Dynamic Vendor Visual Registry hydrated from `GET /api/vendors`.
 *
 * Pre-seeded with the 3 built-in vendors for zero-flash initial render, and automatically
 * expands at runtime whenever a new `VendorPlugin` (e.g. Cursor, Windsurf, Cline) is registered
 * on the backend — zero frontend code edits required.
 */

import { useSyncExternalStore } from "react";
import type { Vendor, VendorDescriptor } from "../api/types";

export interface VendorVisualMeta {
  id: string;
  name: string;
  shortName: string;
  accentColor: string;
  badgeClass: string;
  hasBuiltinThemeVars: boolean;
  instructionsFile?: string;
  surfaces: string[];
}

const BUILTIN_CSS_VENDORS = new Set(["codex", "claude", "antigravity"]);

const DEFAULT_DESCRIPTORS: VendorDescriptor[] = [
  {
    id: "codex",
    display_name: "OpenAI Codex",
    short_name: "Codex",
    accent_color: "#10b981",
    instructions_file: "AGENTS.md",
    surfaces: ["cli", "desktop"],
  },
  {
    id: "claude",
    display_name: "Claude Code",
    short_name: "Claude",
    accent_color: "#e8875a",
    instructions_file: "CLAUDE.md",
    surfaces: ["cli", "desktop"],
  },
  {
    id: "antigravity",
    display_name: "Antigravity",
    short_name: "Antigravity",
    accent_color: "#818cf8",
    instructions_file: "GEMINI.md",
    surfaces: ["cli", "desktop"],
  },
];

function toVisualMeta(d: VendorDescriptor): VendorVisualMeta {
  const key = d.id.toLowerCase();
  const hasBuiltin = BUILTIN_CSS_VENDORS.has(key);
  return {
    id: key,
    name: d.display_name || key,
    shortName: d.short_name || d.display_name || key,
    accentColor: d.accent_color || "#8b8b8b",
    badgeClass: hasBuiltin ? `ui-vbadge-${key}` : "ui-vbadge-other",
    hasBuiltinThemeVars: hasBuiltin,
    instructionsFile: d.instructions_file || undefined,
    surfaces: d.surfaces || ["cli", "desktop"],
  };
}

let _orderedList: VendorVisualMeta[] = DEFAULT_DESCRIPTORS.map(toVisualMeta);
let _orderedIds: Vendor[] = _orderedList.map((m) => m.id);
let _registryMap: Record<string, VendorVisualMeta> = Object.fromEntries(
  _orderedList.map((m) => [m.id, m]),
);
const _subscribers = new Set<() => void>();

export function syncVendorDescriptors(descriptors: VendorDescriptor[]): void {
  if (!descriptors || descriptors.length === 0) return;
  const nextList = descriptors.map(toVisualMeta);
  const prevSig = _orderedList.map((m) => `${m.id}:${m.name}:${m.accentColor}`).join("|");
  const nextSig = nextList.map((m) => `${m.id}:${m.name}:${m.accentColor}`).join("|");
  if (prevSig === nextSig) return;

  _orderedList = nextList;
  _orderedIds = nextList.map((m) => m.id);
  _registryMap = Object.fromEntries(nextList.map((m) => [m.id, m]));
  for (const fn of _subscribers) {
    fn();
  }
}

function subscribe(listener: () => void): () => void {
  _subscribers.add(listener);
  return () => {
    _subscribers.delete(listener);
  };
}

export function getRegisteredVendorIds(): Vendor[] {
  return _orderedIds;
}

export function useVendorIds(): Vendor[] {
  return useSyncExternalStore(subscribe, () => _orderedIds, () => _orderedIds);
}

export function useVendors(): VendorVisualMeta[] {
  return useSyncExternalStore(subscribe, () => _orderedList, () => _orderedList);
}

export function getVendorMeta(vendor: Vendor | string): VendorVisualMeta {
  const key = String(vendor || "").toLowerCase();
  if (_registryMap[key]) {
    return _registryMap[key];
  }
  const formatted = key ? key.charAt(0).toUpperCase() + key.slice(1) : "Unknown";
  return {
    id: key,
    name: formatted,
    shortName: formatted,
    accentColor: "#8b8b8b",
    badgeClass: "ui-vbadge-other",
    hasBuiltinThemeVars: false,
    surfaces: ["cli", "desktop"],
  };
}
