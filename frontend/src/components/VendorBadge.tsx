import type { Vendor } from "../api/types";

export const VENDOR_NAMES: Record<Vendor, string> = {
  codex: "Codex",
  claude: "Claude Code",
  antigravity: "Antigravity",
};

export function VendorBadge({ vendor }: { vendor: Vendor | string }) {
  const label = VENDOR_NAMES[vendor as Vendor] || vendor;
  return <span className={`vbadge vbadge-${vendor}`}>{label}</span>;
}

export function formatShortTime(iso?: string | null): string {
  if (!iso) return "";
  try {
    return new Date(iso).toLocaleString("zh-CN", {
      month: "2-digit",
      day: "2-digit",
      hour: "2-digit",
      minute: "2-digit",
    });
  } catch {
    return iso.slice(0, 16);
  }
}
