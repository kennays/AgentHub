/**
 * Centralized Vendor Visual Registry.
 * Supports initial 3 vendors (Codex, Claude Code, Antigravity) and provides
 * O(1) graceful visual fallback for any future Vendor #N (Cursor, Windsurf, OpenCode, etc.).
 */

import type { Vendor } from "../api/types";

export interface VendorVisualMeta {
  id: string;
  name: string;
  shortName: string;
  badgeClass: string;
  instructionsFile?: string;
}

export const KNOWN_VENDORS: Vendor[] = ["codex", "claude", "antigravity"];

const REGISTRY: Record<string, VendorVisualMeta> = {
  codex: {
    id: "codex",
    name: "OpenAI Codex",
    shortName: "Codex",
    badgeClass: "ui-vbadge-codex",
    instructionsFile: "AGENTS.md",
  },
  claude: {
    id: "claude",
    name: "Claude Code",
    shortName: "Claude",
    badgeClass: "ui-vbadge-claude",
    instructionsFile: "CLAUDE.md",
  },
  antigravity: {
    id: "antigravity",
    name: "Antigravity",
    shortName: "Antigravity",
    badgeClass: "ui-vbadge-antigravity",
    instructionsFile: "GEMINI.md",
  },
};

export function getVendorMeta(vendor: Vendor | string): VendorVisualMeta {
  const key = String(vendor || "").toLowerCase();
  if (REGISTRY[key]) {
    return REGISTRY[key];
  }
  const formatted = key ? key.charAt(0).toUpperCase() + key.slice(1) : "Unknown";
  return {
    id: key,
    name: formatted,
    shortName: formatted,
    badgeClass: "ui-vbadge-other",
  };
}
