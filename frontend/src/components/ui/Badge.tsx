import type { HTMLAttributes, ReactNode } from "react";
import type { Vendor } from "../../api/types";
import { getVendorMeta } from "../../theme/vendors";

export type BadgeTone = "neutral" | "accent" | "success" | "warning" | "danger" | "info";

export function Badge({
  tone = "neutral",
  mono = false,
  children,
  className,
  ...rest
}: HTMLAttributes<HTMLSpanElement> & {
  tone?: BadgeTone;
  mono?: boolean;
  children: ReactNode;
}) {
  const cls = [
    "ui-badge",
    `ui-badge-${tone}`,
    mono ? "ui-badge-mono" : "",
    className || "",
  ]
    .filter(Boolean)
    .join(" ");

  return (
    <span className={cls} {...rest}>
      {children}
    </span>
  );
}

export function VendorBadge({
  vendor,
  short = false,
}: {
  vendor: Vendor | string;
  short?: boolean;
}) {
  const meta = getVendorMeta(vendor);
  return (
    <span className={`ui-vbadge ${meta.badgeClass}`}>
      <span className="ui-vbadge-dot" />
      <span>{short ? meta.shortName : meta.name}</span>
    </span>
  );
}
