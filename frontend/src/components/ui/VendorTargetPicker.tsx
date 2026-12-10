import { Check } from "lucide-react";
import type { Vendor } from "../../api/types";
import { getVendorMeta, KNOWN_VENDORS } from "../../theme/vendors";

export function VendorTargetPicker({
  selected,
  onChange,
  vendors = KNOWN_VENDORS,
}: {
  selected: Vendor[];
  onChange: (next: Vendor[]) => void;
  vendors?: Vendor[];
}) {
  const toggle = (v: Vendor) => {
    if (selected.includes(v)) {
      onChange(selected.filter((item) => item !== v));
    } else {
      onChange([...selected, v]);
    }
  };

  return (
    <div className="ui-vendor-picker">
      {vendors.map((v) => {
        const active = selected.includes(v);
        const meta = getVendorMeta(v);
        return (
          <button
            key={v}
            type="button"
            className={`ui-vendor-pick-chip ${active ? "is-selected" : ""}`}
            onClick={() => toggle(v)}
          >
            <span className={`ui-vbadge ${meta.badgeClass}`} style={{ padding: "0 6px" }}>
              <span className="ui-vbadge-dot" />
              {meta.shortName}
            </span>
            {meta.instructionsFile && (
              <span style={{ fontSize: 11, color: "var(--text-tertiary)", fontFamily: "var(--font-mono)" }}>
                {meta.instructionsFile}
              </span>
            )}
            {active && <Check size={13} color="var(--accent)" />}
          </button>
        );
      })}
    </div>
  );
}
