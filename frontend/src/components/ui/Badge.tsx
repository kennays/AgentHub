import type { CSSProperties, HTMLAttributes, ReactNode } from "react";
import type { Vendor } from "../../api/types";
import { getVendorMeta, useVendors } from "../../theme/vendors";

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
  const cls = ["ui-badge", `ui-badge-${tone}`, mono ? "ui-badge-mono" : "", className || ""]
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
  vendor: Vendor;
  short?: boolean;
}) {
  useVendors();
  const meta = getVendorMeta(vendor);
  const dynamicStyle: CSSProperties | undefined = meta.hasBuiltinThemeVars
    ? undefined
    : {
        color: meta.accentColor,
        borderColor: `${meta.accentColor}4d`,
        backgroundColor: `${meta.accentColor}1f`,
      };

  return (
    <span className={`ui-vbadge ${meta.badgeClass}`} style={dynamicStyle}>
      <span
        className="ui-vbadge-dot"
        style={meta.hasBuiltinThemeVars ? undefined : { background: meta.accentColor }}
      />
      <span>{short ? meta.shortName : meta.name}</span>
    </span>
  );
}
