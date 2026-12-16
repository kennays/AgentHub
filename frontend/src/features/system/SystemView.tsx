import { useQueryClient } from "@tanstack/react-query";
import {
  ArrowRight,
  Cloud,
  Cpu,
  GitCompareArrows,
  History,
  Plus,
  RefreshCw,
  Save,
  ShieldCheck,
  Trash2,
} from "lucide-react";
import { useEffect, useState } from "react";
import { hubApi } from "../../api/client";
import {
  queryKeys,
  useMigrationsQuery,
  useSchemaHealthQuery,
  useSystemStatusQuery,
} from "../../api/queries";
import { Badge, Button, CopyBlock, useToast, VendorBadge } from "../../components/ui";
import { useI18n } from "../../i18n/I18nProvider";

export function SystemView() {
  const { t, fmt, formatShortTime } = useI18n();
  const toast = useToast();
  const qc = useQueryClient();

  const statusQuery = useSystemStatusQuery();
  const schemaQuery = useSchemaHealthQuery();
  const migrationsQuery = useMigrationsQuery();

  const status = statusQuery.data || null;
  const drifts = schemaQuery.data?.notices || [];
  const migrations = migrationsQuery.data || [];

  const [mappings, setMappings] = useState<
    Array<{ label: string; remote_prefix: string; local_prefix: string }>
  >([]);
  const [reloadingSpecs, setReloadingSpecs] = useState(false);
  const [savingMappings, setSavingMappings] = useState(false);

  const firstError = statusQuery.error || schemaQuery.error || migrationsQuery.error;
  useEffect(() => {
    if (firstError) {
      toast.error((firstError as Error).message);
    }
  }, [firstError, toast]);

  useEffect(() => {
    if (statusQuery.data?.path_mappings) {
      setMappings(statusQuery.data.path_mappings);
    }
  }, [statusQuery.data?.path_mappings]);

  const reload = () => {
    void qc.invalidateQueries({ queryKey: queryKeys.systemStatus });
    void qc.invalidateQueries({ queryKey: queryKeys.schemaHealth });
    void qc.invalidateQueries({ queryKey: queryKeys.migrations });
  };

  const handleReloadSpecs = async () => {
    setReloadingSpecs(true);
    try {
      await hubApi.reloadToolSpecs();
      toast.success(t.system.drift.reloadedToast);
      await reload();
    } catch (e: unknown) {
      toast.error((e as Error).message);
    } finally {
      setReloadingSpecs(false);
    }
  };

  const handleSaveMappings = async () => {
    setSavingMappings(true);
    try {
      const cleaned = mappings.filter(
        (m) => m.remote_prefix.trim() !== "" || m.local_prefix.trim() !== "",
      );
      await hubApi.savePathMappings(cleaned);
      toast.success(t.system.pathMap.savedToast);
      await reload();
    } catch (e: unknown) {
      toast.error((e as Error).message);
    } finally {
      setSavingMappings(false);
    }
  };

  return (
    <main className="ah-canvas">
      <header className="ah-canvas-header">
        <div className="ah-canvas-title-row">
          <ShieldCheck size={16} color="var(--accent)" />
          <span className="ah-canvas-title">{t.system.headerTitle}</span>
        </div>
      </header>

      <div className="ah-canvas-scroll">
        <div className="ah-stack">
          {/* 1. Vendor Schema Evolution & Forward-Compat Drift Monitor */}
          <div className="ui-card">
            <div className="ui-card-header">
              <div style={{ display: "flex", flexDirection: "column", gap: 4 }}>
                <div className="ui-card-title">
                  <ShieldCheck size={16} color="var(--success-text)" />
                  <span>{t.system.drift.title}</span>
                </div>
                <div className="ui-card-desc">{t.system.drift.desc}</div>
              </div>
              <div style={{ display: "flex", alignItems: "center", gap: 8, flexShrink: 0 }}>
                <Badge tone={drifts.length > 0 ? "warning" : "success"}>
                  {fmt(t.system.drift.badgeCount, { count: drifts.length })}
                </Badge>
                <Button
                  size="sm"
                  icon={<RefreshCw size={12} />}
                  loading={reloadingSpecs}
                  onClick={handleReloadSpecs}
                >
                  {t.system.drift.reloadBtn}
                </Button>
              </div>
            </div>

            {drifts.length > 0 && (
              <div className="ui-table-wrap" style={{ maxHeight: 240 }}>
                <table className="ui-table tabular-nums">
                  <thead>
                    <tr>
                      <th>{t.system.drift.colVendor}</th>
                      <th>{t.system.drift.colComponent}</th>
                      <th>{t.system.drift.colKind}</th>
                      <th>{t.system.drift.colIdentifier}</th>
                      <th>{t.system.drift.colCount}</th>
                    </tr>
                  </thead>
                  <tbody>
                    {drifts.map((d, idx) => (
                      <tr key={idx}>
                        <td>
                          <VendorBadge vendor={d.vendor} short />
                        </td>
                        <td>
                          <code>{d.component}</code>
                        </td>
                        <td>{d.kind}</td>
                        <td>
                          <code>{d.identifier}</code>
                          {d.sample_keys.length > 0 && (
                            <span style={{ color: "var(--text-tertiary)", marginLeft: 6 }}>
                              ({d.sample_keys.join(", ")})
                            </span>
                          )}
                        </td>
                        <td>{d.count}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>

          {/* 2. Runtime OSPlatformAdapter & Cloud/Command Seams */}
          {status && (
            <div className="ah-card-grid">
              <div className="ui-card">
                <div className="ui-card-title">
                  <Cpu size={15} color="var(--accent)" />
                  <span>{t.system.runtime.title}</span>
                </div>
                <div className="ui-card-desc" style={{ display: "flex", flexDirection: "column", gap: 6 }}>
                  <div>
                    <strong>{t.system.runtime.osLabel}:</strong> <code>{status.os}</code>
                  </div>
                  <div style={{ wordBreak: "break-all" }}>
                    <strong>{t.system.runtime.pythonLabel}:</strong>{" "}
                    <code>{status.python_executable}</code> ({status.python_version})
                  </div>
                  <div>
                    <strong>{t.system.runtime.deviceIdLabel}:</strong> <code>{status.device_id}</code>
                  </div>
                  {status.detected_paths && Object.keys(status.detected_paths).length > 0 && (
                    <div style={{ marginTop: 4, display: "flex", flexDirection: "column", gap: 3 }}>
                      <strong>{t.system.runtime.detectedPathsLabel}:</strong>
                      {Object.entries(status.detected_paths).map(([k, v]) => (
                        <div key={k} style={{ fontSize: 11, fontFamily: "var(--font-mono)", color: "var(--text-tertiary)" }}>
                          {k}: {v}
                        </div>
                      ))}
                    </div>
                  )}
                </div>
              </div>

              <div className="ui-card">
                <div className="ui-card-title">
                  <Cloud size={15} color="var(--accent)" />
                  <span>{t.system.cloud.title}</span>
                </div>
                <div className="ui-card-desc" style={{ display: "flex", flexDirection: "column", gap: 8 }}>
                  <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
                    <strong>{t.system.cloud.tierLabel}:</strong>
                    <Badge tone="accent">{status.account.tier}</Badge>
                    <Badge tone="success">{t.system.cloud.localFullAccess}</Badge>
                  </div>
                  <div>
                    <strong>{t.system.cloud.syncLabel}:</strong>{" "}
                    {status.cloud_sync_connected
                      ? t.system.cloud.syncConnected
                      : t.system.cloud.syncLocalOnly}
                  </div>
                  <div>
                    <strong>{t.system.cloud.cmdBusLabel}:</strong>{" "}
                    <span>{t.system.cloud.cmdBusDesc}</span>
                  </div>
                </div>
              </div>
            </div>
          )}

          {/* 3. Multi-Machine Workspace Path Mappings */}
          <div className="ui-card">
            <div className="ui-card-header">
              <div className="ui-card-title">
                <GitCompareArrows size={15} color="var(--accent)" />
                <span>{t.system.pathMap.title}</span>
              </div>
              <div style={{ display: "flex", gap: 8 }}>
                <Button
                  size="sm"
                  icon={<Plus size={12} />}
                  onClick={() =>
                    setMappings((cur) => [
                      ...cur,
                      { label: t.system.pathMap.defaultLabel, remote_prefix: "", local_prefix: "" },
                    ])
                  }
                >
                  {t.system.pathMap.addBtn}
                </Button>
                <Button
                  size="sm"
                  variant="primary"
                  icon={<Save size={12} />}
                  loading={savingMappings}
                  onClick={handleSaveMappings}
                >
                  {t.system.pathMap.saveBtn}
                </Button>
              </div>
            </div>

            {mappings.length === 0 ? (
              <div className="ui-card-desc">{t.system.pathMap.emptyHint}</div>
            ) : (
              <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
                {mappings.map((m, idx) => (
                  <div key={idx} style={{ display: "flex", alignItems: "center", gap: 8 }}>
                    <input
                      className="ui-input"
                      style={{ flex: 1 }}
                      placeholder={t.system.pathMap.sourcePlaceholder}
                      value={m.remote_prefix}
                      onChange={(e) =>
                        setMappings((cur) =>
                          cur.map((item, i) =>
                            i === idx ? { ...item, remote_prefix: e.target.value } : item,
                          ),
                        )
                      }
                    />
                    <ArrowRight size={14} color="var(--text-tertiary)" style={{ flexShrink: 0 }} />
                    <input
                      className="ui-input"
                      style={{ flex: 1 }}
                      placeholder={t.system.pathMap.localPlaceholder}
                      value={m.local_prefix}
                      onChange={(e) =>
                        setMappings((cur) =>
                          cur.map((item, i) =>
                            i === idx ? { ...item, local_prefix: e.target.value } : item,
                          ),
                        )
                      }
                    />
                    <Button
                      size="sm"
                      variant="danger"
                      icon={<Trash2 size={12} />}
                      onClick={() => setMappings((cur) => cur.filter((_, i) => i !== idx))}
                    />
                  </div>
                ))}
              </div>
            )}
          </div>

          {/* 4. Cross-Vendor Migration Audit History */}
          <div className="ui-card">
            <div className="ui-card-title tabular-nums">
              <History size={15} color="var(--accent)" />
              <span>{fmt(t.system.migrations.title, { count: migrations.length })}</span>
            </div>

            {migrations.length === 0 ? (
              <div className="ui-card-desc">{t.system.migrations.empty}</div>
            ) : (
              <div style={{ display: "flex", flexDirection: "column", gap: 12 }}>
                {migrations.map((m, idx) => (
                  <div
                    key={idx}
                    style={{
                      borderTop: idx === 0 ? "none" : "1px solid var(--border-subtle)",
                      paddingTop: idx === 0 ? 0 : 12,
                      display: "flex",
                      flexDirection: "column",
                      gap: 8,
                    }}
                  >
                    <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", flexWrap: "wrap", gap: 8 }}>
                      <div style={{ display: "inline-flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                        <VendorBadge vendor={m.source_vendor} short />
                        <ArrowRight size={13} color="var(--text-tertiary)" />
                        <VendorBadge vendor={m.target_vendor} short />
                        <span className="tabular-nums" style={{ fontSize: "var(--text-xs)", color: "var(--text-secondary)" }}>
                          {fmt(t.system.migrations.stats, {
                            events: m.events_migrated,
                            thinking: m.thinking_blocks_migrated,
                            tools: m.tool_calls_translated,
                          })}
                        </span>
                      </div>
                      <span className="tabular-nums" style={{ fontSize: "var(--text-2xs)", color: "var(--text-tertiary)" }}>
                        {formatShortTime(m.created_at)}
                      </span>
                    </div>

                    {m.resume_command && <CopyBlock text={m.resume_command} />}
                  </div>
                ))}
              </div>
            )}
          </div>
        </div>
      </div>
    </main>
  );
}
