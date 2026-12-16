import { Check } from "lucide-react";
import type { Vendor } from "../../api/types";
import { getVendorMeta, useVendorIds } from "../../theme/vendors";

export function VendorTargetPicker({
  selected,
  onChange,
  vendors,
}: {
  selected: Vendor[];
  onChange: (next: Vendor[]) => void;
  vendors?: Vendor[];
}) {
  const registeredIds = useVendorIds();
  const effectiveVendors = vendors || registeredIds;

  const toggle = (v: Vendor) => {
    if (selected.includes(v)) {
      onChange(selected.filter((item) => item !== v));
    } else {
      onChange([...selected, v]);
    }
  };

  return (
    <div className="ui-vendor-picker">
      {effectiveVendors.map((v) => {
        const active = selected.includes(v);
        const meta = getVendorMeta(v);
        return (
          <button
            key={v}
            type="button"
            className={`ui-vendor-pick-chip ${active ? "is-selected" : ""}`}
            onClick={() => toggle(v)}
          >
            <span
              className={`ui-vbadge ${meta.badgeClass}`}
              style={
                meta.hasBuiltinThemeVars
                  ? { padding: "0 6px" }
                  : {
                      padding: "0 6px",
                      color: meta.accentColor,
                      borderColor: `${meta.accentColor}4d`,
                      backgroundColor: `${meta.accentColor}1f`,
                    }
              }
            >
              <span
                className="ui-vbadge-dot"
                style={meta.hasBuiltinThemeVars ? undefined : { background: meta.accentColor }}
              />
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
