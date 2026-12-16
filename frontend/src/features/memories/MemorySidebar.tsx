import { Lock, Plus } from "lucide-react";
import type { MemoryItem } from "../../api/types";
import { Badge, Button, SearchInput, SegmentedControl, VendorBadge } from "../../components/ui";
import { useI18n } from "../../i18n/I18nProvider";
import { getVendorMeta, useVendorIds } from "../../theme/vendors";

export function MemorySidebar({
  vendor,
  onVendorChange,
  filter,
  onFilterChange,
  items,
  selectedPath,
  onSelect,
  onOpenCreate,
}: {
  vendor: string;
  onVendorChange: (v: string) => void;
  filter: string;
  onFilterChange: (q: string) => void;
  items: MemoryItem[];
  selectedPath: string | null;
  onSelect: (m: MemoryItem) => void;
  onOpenCreate: () => void;
}) {
  const { t, formatBytes, normalizeProjectLabel } = useI18n();
  const vendorIds = useVendorIds();

  const vendorOptions = [
    { value: "all", label: t.common.all },
    ...vendorIds.map((v) => ({ value: v, label: getVendorMeta(v).shortName })),
  ];

  return (
    <aside className="ah-explorer">
      <div className="ah-explorer-header">
        <div className="ah-explorer-title-row">
          <span className="ah-explorer-title tabular-nums">
            <span>{t.memories.sidebarTitle}</span>
            <Badge tone="neutral">{items.length}</Badge>
          </span>
          <Button size="sm" variant="primary" icon={<Plus size={12.5} />} onClick={onOpenCreate}>
            {t.common.create}
          </Button>
        </div>

        <SearchInput
          value={filter}
          onChange={onFilterChange}
          placeholder={t.memories.searchPlaceholder}
          clearTitle={t.common.clear}
        />

        <SegmentedControl
          fullWidth
          options={vendorOptions}
          value={vendor}
          onChange={onVendorChange}
        />
      </div>

      <div className="ah-explorer-list tabular-nums">
        {items.map((m) => {
          const active = selectedPath === m.file_path;
          return (
            <div
              key={m.id}
              className={`ah-list-item ${active ? "is-active" : ""}`}
              onClick={() => onSelect(m)}
            >
              <div className="ah-list-item-top">
                <VendorBadge vendor={m.vendor} short />
                <div style={{ display: "inline-flex", alignItems: "center", gap: 4 }}>
                  {!m.writable && (
                    <Badge tone="warning" title={t.common.readOnly}>
                      <Lock size={10} />
                    </Badge>
                  )}
                  <Badge tone="neutral">{m.scope}</Badge>
                </div>
              </div>

              <div className="ah-list-item-title" title={m.title}>
                {m.title}
              </div>

              <div className="ah-list-item-meta">
                <span style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                  {normalizeProjectLabel(m.project_path || t.common.globalScope)}
                </span>
                <span style={{ flexShrink: 0 }}>{formatBytes(m.size_bytes)}</span>
              </div>
            </div>
          );
        })}

        {items.length === 0 && (
          <div style={{ padding: "28px 14px", textAlign: "center", fontSize: "var(--text-xs)", color: "var(--text-tertiary)" }}>
            {t.memories.emptyList}
          </div>
        )}
      </div>
    </aside>
  );
}
