import { Brain, Folder, MessageSquare, Minimize2, Trash2, Wrench } from "lucide-react";
import type { SessionSummary } from "../../api/types";
import { Badge, Button, SearchInput, SegmentedControl, Switch, VendorBadge } from "../../components/ui";
import { useI18n } from "../../i18n/I18nProvider";
import { getVendorMeta, useVendorIds } from "../../theme/vendors";

export function SessionSidebar({
  vendor,
  onVendorChange,
  project,
  onProjectChange,
  projects,
  query,
  onQueryChange,
  includeSubagents,
  onIncludeSubagentsChange,
  scope,
  onScopeChange,
  recycleBinCount,
  onEmptyRecycleBin,
  sessions,
  selectedKey,
  onSelectSession,
}: {
  vendor: string;
  onVendorChange: (v: string) => void;
  project: string;
  onProjectChange: (p: string) => void;
  projects: string[];
  query: string;
  onQueryChange: (q: string) => void;
  includeSubagents: boolean;
  onIncludeSubagentsChange: (inc: boolean) => void;
  scope: "active" | "recycle_bin";
  onScopeChange: (s: "active" | "recycle_bin") => void;
  recycleBinCount: number;
  onEmptyRecycleBin: () => void;
  sessions: SessionSummary[];
  selectedKey: string | null;
  onSelectSession: (s: SessionSummary) => void;
}) {
  const { t, fmt, formatShortTime, normalizeProjectLabel } = useI18n();
  const vendorIds = useVendorIds();

  const vendorOptions = [
    { value: "all", label: t.common.all },
    ...vendorIds.map((v) => ({ value: v, label: getVendorMeta(v).shortName })),
  ];

  return (
    <aside className="ah-explorer">
      <div className="ah-explorer-header">
        <SearchInput
          value={query}
          onChange={onQueryChange}
          placeholder={t.sessions.searchPlaceholder}
          clearTitle={t.common.clear}
        />

        <SegmentedControl
          fullWidth
          options={vendorOptions}
          value={vendor}
          onChange={onVendorChange}
        />

        <div style={{ display: "flex", gap: 8, alignItems: "center" }}>
          <select
            className="ui-select"
            style={{ flex: 1, minWidth: 0 }}
            value={project}
            onChange={(e) => onProjectChange(e.target.value)}
          >
            <option value="">{fmt(t.sessions.allProjects, { count: sessions.length })}</option>
            {projects.map((p) => (
              <option key={p} value={p}>
                {p}
              </option>
            ))}
          </select>

          <Switch
            checked={includeSubagents}
            onChange={onIncludeSubagentsChange}
            label={t.sessions.includeSubagents}
          />
        </div>

        <div style={{ display: "flex", gap: 6, alignItems: "center", justifyContent: "space-between" }}>
          <Button
            size="sm"
            variant={scope === "recycle_bin" ? "active-soft" : "secondary"}
            icon={<Trash2 size={12} />}
            onClick={() => onScopeChange(scope === "recycle_bin" ? "active" : "recycle_bin")}
          >
            {fmt(t.sessions.recycleBin.toggleBtn, { count: recycleBinCount })}
          </Button>
          {scope === "recycle_bin" && sessions.length > 0 && (
            <Button size="sm" variant="danger" onClick={onEmptyRecycleBin}>
              {t.sessions.recycleBin.emptyBtn}
            </Button>
          )}
        </div>
      </div>

      <div className="ah-explorer-list tabular-nums">
        {sessions.map((s) => {
          const itemKey = `${s.vendor}:${s.id}`;
          const isActive = selectedKey === itemKey;
          return (
            <div
              key={itemKey}
              className={`ah-list-item ${isActive ? "is-active" : ""}`}
              style={{ contentVisibility: "auto", containIntrinsicSize: "0 76px" }}
              onClick={() => onSelectSession(s)}
            >
              <div className="ah-list-item-top">
                <div style={{ display: "inline-flex", alignItems: "center", gap: 5 }}>
                  <VendorBadge vendor={s.vendor} short />
                  {s.is_source_deleted && <Badge tone="warning">{t.sessions.recycleBin.badge}</Badge>}
                  {!s.is_source_deleted && s.is_archived && (
                    <Badge tone="neutral">{t.sessions.recycleBin.archivedBadge}</Badge>
                  )}
                </div>
                <span style={{ fontSize: 11, color: "var(--text-tertiary)" }}>
                  {formatShortTime(s.source_deleted_at || s.updated_at)}
                </span>
              </div>

              <div className="ah-list-item-title" title={s.title}>
                {s.title}
              </div>

              <div className="ah-list-item-meta">
                <span
                  style={{
                    display: "inline-flex",
                    alignItems: "center",
                    gap: 4,
                    overflow: "hidden",
                    textOverflow: "ellipsis",
                    whiteSpace: "nowrap",
                  }}
                >
                  <Folder size={11} style={{ flexShrink: 0 }} />
                  <span style={{ overflow: "hidden", textOverflow: "ellipsis" }}>
                    {normalizeProjectLabel(s.project_name)}
                  </span>
                </span>

                <span className="ah-meta-cluster">
                  <span className="ah-meta-stat" title="Messages">
                    <MessageSquare size={10.5} />
                    {s.message_count}
                  </span>
                  {s.thinking_count > 0 && (
                    <span className="ah-meta-stat" title="Thinking">
                      <Brain size={10.5} />
                      {s.thinking_count}
                    </span>
                  )}
                  {s.tool_call_count > 0 && (
                    <span className="ah-meta-stat" title="Tools">
                      <Wrench size={10.5} />
                      {s.tool_call_count}
                    </span>
                  )}
                  {s.compaction_count > 0 && (
                    <span className="ah-meta-stat" style={{ color: "var(--warning-text)" }} title="Compacted">
                      <Minimize2 size={10.5} />
                    </span>
                  )}
                </span>
              </div>
            </div>
          );
        })}

        {sessions.length === 0 && (
          <div style={{ padding: "28px 14px", textAlign: "center", fontSize: "var(--text-xs)", color: "var(--text-tertiary)" }}>
            {scope === "recycle_bin" ? t.sessions.recycleBin.emptyRecycleList : t.sessions.emptyList}
          </div>
        )}
      </div>
    </aside>
  );
}
