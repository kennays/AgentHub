import { useCallback, useEffect, useState } from "react";
import {
  ChevronRight,
  Download,
  FileText,
  Pause,
  Play,
  RefreshCw,
  ScrollText,
  Shield,
  Trash2,
  X,
} from "lucide-react";
import { hubApi } from "../../api/client";
import type { LogEntry, LogLevel, LogStats } from "../../api/types";
import {
  Badge,
  Button,
  LinkButton,
  SearchInput,
  SegmentedControl,
  useToast,
  VendorBadge,
  type BadgeTone,
} from "../../components/ui";
import { useI18n } from "../../i18n/I18nProvider";
import { getVendorMeta, useVendorIds } from "../../theme/vendors";

function levelTone(level: string): BadgeTone {
  switch (level.toUpperCase()) {
    case "ERROR":
    case "CRITICAL":
      return "danger";
    case "WARNING":
      return "warning";
    case "DEBUG":
      return "neutral";
    default:
      return "info";
  }
}

export function LogsView({ active = true }: { active?: boolean }) {
  const { t, fmt, formatBytes } = useI18n();
  const toast = useToast();
  const vendorIds = useVendorIds();

  const [stats, setStats] = useState<LogStats | null>(null);
  const [entries, setEntries] = useState<LogEntry[]>([]);
  const [levelFilter, setLevelFilter] = useState<string>("ALL");
  const [moduleFilter, setModuleFilter] = useState<string>("");
  const [vendorFilter, setVendorFilter] = useState<string>("all");
  const [traceFilter, setTraceFilter] = useState<string>("");
  const [query, setQuery] = useState<string>("");
  const [debouncedQuery, setDebouncedQuery] = useState<string>("");
  const [source, setSource] = useState<"memory" | "file">("memory");
  const [autoRefresh, setAutoRefresh] = useState<boolean>(true);
  const [loading, setLoading] = useState<boolean>(false);

  const loggerModules = [
    { key: "", label: t.logs.modules.all },
    { key: "agenthub.api", label: t.logs.modules.api },
    { key: "agenthub.hub", label: t.logs.modules.hub },
    { key: "agenthub.adapter.codex", label: t.logs.modules.codex },
    { key: "agenthub.adapter.claude", label: t.logs.modules.claude },
    { key: "agenthub.adapter.antigravity", label: t.logs.modules.antigravity },
    { key: "agenthub.frontend", label: t.logs.modules.frontend },
    { key: "agenthub.schema_drift", label: t.logs.modules.drift },
    { key: "agenthub.command_bus", label: t.logs.modules.commandBus },
  ];

  useEffect(() => {
    const timer = window.setTimeout(() => setDebouncedQuery(query), 220);
    return () => window.clearTimeout(timer);
  }, [query]);

  const fetchLogs = useCallback(async () => {
    setLoading(true);
    try {
      const res = await hubApi.getLogs({
        level: levelFilter,
        logger_prefix: moduleFilter,
        vendor: vendorFilter,
        q: debouncedQuery,
        trace_id: traceFilter,
        limit: 250,
        source,
      });
      setStats(res.stats);
      setEntries(res.entries);
    } catch (e: unknown) {
      toast.error(fmt(t.logs.loadFailedToast, { error: (e as Error).message }));
    } finally {
      setLoading(false);
    }
  }, [levelFilter, moduleFilter, vendorFilter, debouncedQuery, traceFilter, source, toast, fmt, t.logs.loadFailedToast]);

  useEffect(() => {
    void fetchLogs();
  }, [fetchLogs]);

  useEffect(() => {
    if (!active || !autoRefresh) return;
    const timer = window.setInterval(() => {
      void fetchLogs();
    }, 2800);
    return () => window.clearInterval(timer);
  }, [active, autoRefresh, fetchLogs]);

  const handleLevelChange = async (nextLevel: LogLevel) => {
    try {
      const res = await hubApi.setLogLevel(nextLevel);
      setStats(res.stats);
      toast.success(fmt(t.logs.levelChangedToast, { level: res.level }));
      fetchLogs();
    } catch (e: unknown) {
      toast.error((e as Error).message);
    }
  };

  const handleClearMemory = async () => {
    try {
      const res = await hubApi.clearLogs();
      setStats(res.stats);
      if (source === "memory") setEntries([]);
      toast.info(t.logs.clearedToast);
    } catch (e: unknown) {
      toast.error((e as Error).message);
    }
  };

  return (
    <main className="ah-canvas">
      <header className="ah-canvas-header">
        <div className="ah-canvas-header-main">
          <div className="ah-canvas-title-row">
            <ScrollText size={16} color="var(--accent)" />
            <span className="ah-canvas-title">{t.logs.headerTitle}</span>
          </div>
          <div className="ah-canvas-subtitle">{t.logs.headerSub}</div>
        </div>

        <div className="ah-canvas-actions">
          <Button
            variant={autoRefresh ? "active-soft" : "secondary"}
            icon={autoRefresh ? <Pause size={12.5} /> : <Play size={12.5} />}
            title={t.logs.liveTooltip}
            onClick={() => setAutoRefresh((v) => !v)}
          >
            {autoRefresh ? t.logs.liveTracking : t.logs.pausedTracking}
          </Button>

          <Button
            icon={<RefreshCw size={12.5} className={loading ? "spin" : ""} />}
            onClick={fetchLogs}
          >
            {t.common.refresh}
          </Button>

          <Button icon={<Trash2 size={12.5} />} onClick={handleClearMemory}>
            {t.logs.clearMemoryBtn}
          </Button>

          <LinkButton
            variant="primary"
            icon={<Download size={12.5} />}
            href={hubApi.diagnosticExportUrl()}
            download
          >
            {t.logs.exportBundleBtn}
          </LinkButton>
        </div>
      </header>

      <div className="ah-canvas-scroll">
        <div className="ah-stack">
          {/* 1. Stats & Runtime Log Level */}
          {stats && (
            <div className="ui-card">
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", flexWrap: "wrap", gap: 10 }}>
                <div style={{ display: "inline-flex", alignItems: "center", gap: 8, flexWrap: "wrap", fontSize: "var(--text-xs)" }}>
                  <span style={{ color: "var(--text-secondary)" }}>
                    {t.logs.logDirLabel} <code>{stats.log_dir}</code>
                  </span>
                  <Badge tone="success">
                    <Shield size={10.5} />
                    <span>{t.logs.redactionBadge}</span>
                  </Badge>
                </div>

                <div style={{ display: "inline-flex", alignItems: "center", gap: 8 }}>
                  <span style={{ fontSize: "var(--text-xs)", color: "var(--text-secondary)" }}>
                    {t.logs.captureLevelLabel}:
                  </span>
                  <SegmentedControl<LogLevel>
                    value={stats.level}
                    onChange={handleLevelChange}
                    options={[
                      { value: "DEBUG", label: "DEBUG" },
                      { value: "INFO", label: "INFO" },
                      { value: "WARNING", label: "WARNING" },
                      { value: "ERROR", label: "ERROR" },
                    ]}
                  />
                </div>
              </div>

              <div className="tabular-nums" style={{ display: "flex", flexWrap: "wrap", gap: 6 }}>
                <Badge tone="info" mono>INFO: {stats.counts.INFO || 0}</Badge>
                <Badge tone="warning" mono>WARNING: {stats.counts.WARNING || 0}</Badge>
                <Badge tone="danger" mono>ERROR: {stats.counts.ERROR || 0}</Badge>
                <Badge tone="neutral" mono>DEBUG: {stats.counts.DEBUG || 0}</Badge>
                {stats.files.map((f) => (
                  <Badge key={f.name} tone="neutral" mono title={f.path}>
                    <FileText size={10.5} />
                    <span>
                      {f.name} ({formatBytes(f.size_bytes)})
                    </span>
                  </Badge>
                ))}
              </div>
            </div>
          )}

          {/* 2. Multi-Dimensional Filter Bar */}
          <div
            className="ui-card"
            style={{
              flexDirection: "row",
              flexWrap: "wrap",
              alignItems: "center",
              gap: 8,
              padding: "10px 12px",
            }}
          >
            <select
              className="ui-select"
              style={{ width: "auto" }}
              value={source}
              onChange={(e) => setSource(e.target.value as "memory" | "file")}
            >
              <option value="memory">{t.logs.filters.sourceMemory}</option>
              <option value="file">{t.logs.filters.sourceFile}</option>
            </select>

            <select
              className="ui-select"
              style={{ width: "auto" }}
              value={levelFilter}
              onChange={(e) => setLevelFilter(e.target.value)}
            >
              <option value="ALL">{t.logs.filters.levelAll}</option>
              <option value="DEBUG">{t.logs.filters.levelDebug}</option>
              <option value="INFO">{t.logs.filters.levelInfo}</option>
              <option value="WARNING">{t.logs.filters.levelWarning}</option>
              <option value="ERROR">{t.logs.filters.levelError}</option>
            </select>

            <select
              className="ui-select"
              style={{ width: "auto" }}
              value={moduleFilter}
              onChange={(e) => setModuleFilter(e.target.value)}
            >
              {loggerModules.map((m) => (
                <option key={m.key} value={m.key}>
                  {m.label}
                </option>
              ))}
            </select>

            <select
              className="ui-select"
              style={{ width: "auto" }}
              value={vendorFilter}
              onChange={(e) => setVendorFilter(e.target.value)}
            >
              <option value="all">{t.logs.filters.allVendors}</option>
              {vendorIds.map((v) => (
                <option key={v} value={v}>
                  {getVendorMeta(v).name}
                </option>
              ))}
            </select>

            <div style={{ flex: 1, minWidth: 220 }}>
              <SearchInput
                value={query}
                onChange={setQuery}
                placeholder={t.logs.filters.searchPlaceholder}
                clearTitle={t.common.clear}
              />
            </div>

            {traceFilter && (
              <Button
                size="sm"
                variant="active-soft"
                icon={<X size={11.5} />}
                onClick={() => setTraceFilter("")}
              >
                {fmt(t.logs.filters.traceChip, { trace: traceFilter })}
              </Button>
            )}
          </div>

          {/* 3. Structured Log Stream */}
          <div className="ui-card" style={{ padding: 0, overflow: "hidden" }}>
            {entries.length === 0 ? (
              <div style={{ padding: "28px 16px", textAlign: "center", fontSize: "var(--text-xs)", color: "var(--text-tertiary)" }}>
                {t.logs.empty}
              </div>
            ) : (
              <div style={{ display: "flex", flexDirection: "column" }}>
                {entries.map((item, idx) => {
                  const hasDetails =
                    Object.keys(item.context || {}).length > 0 || Boolean(item.exception);
                  const timePart = item.timestamp.replace("T", " ").replace("Z", "");

                  return (
                    <div
                      key={`${item.seq || idx}-${item.timestamp}`}
                      style={{
                        borderTop: idx === 0 ? "none" : "1px solid var(--border-subtle)",
                        padding: "9px 14px",
                        display: "flex",
                        flexDirection: "column",
                        gap: 5,
                      }}
                    >
                      <div style={{ display: "flex", alignItems: "center", gap: 7, flexWrap: "wrap" }}>
                        <span
                          className="tabular-nums"
                          style={{
                            fontFamily: "var(--font-mono)",
                            fontSize: 11,
                            color: "var(--text-tertiary)",
                          }}
                        >
                          {timePart}
                        </span>

                        <Badge tone={levelTone(item.level)} mono>
                          {item.level}
                        </Badge>

                        <code style={{ fontSize: 11, color: "var(--text-secondary)" }}>
                          {item.logger}
                        </code>

                        {item.vendor && <VendorBadge vendor={item.vendor} short />}

                        {item.surface && (
                          <Badge tone="neutral" mono>
                            surface:{item.surface}
                          </Badge>
                        )}

                        {item.event && (
                          <Badge tone="neutral" mono>
                            {item.event}
                          </Badge>
                        )}

                        {item.duration_ms != null && (
                          <span
                            className="tabular-nums"
                            style={{
                              fontSize: 11,
                              color: "var(--text-tertiary)",
                              fontFamily: "var(--font-mono)",
                            }}
                          >
                            {item.duration_ms}ms
                          </span>
                        )}

                        {item.trace_id && (
                          <button
                            type="button"
                            className="ui-badge ui-badge-neutral ui-badge-mono"
                            style={{ marginLeft: "auto", cursor: "pointer" }}
                            onClick={() =>
                              setTraceFilter((cur) => (cur === item.trace_id ? "" : item.trace_id))
                            }
                          >
                            #{item.trace_id}
                          </button>
                        )}
                      </div>

                      <div
                        style={{
                          fontSize: "var(--text-xs)",
                          color: "var(--text-primary)",
                          wordBreak: "break-word",
                          lineHeight: 1.5,
                        }}
                      >
                        {item.message}
                      </div>

                      {hasDetails && (
                        <details className="ah-step-fold" style={{ marginTop: 2 }}>
                          <summary className="ah-step-summary" style={{ padding: "5px 10px" }}>
                            <ChevronRight size={12} className="ah-step-chevron" />
                            <span>
                              {item.exception ? t.logs.viewException : t.logs.viewContext}
                            </span>
                            <span style={{ marginLeft: "auto", opacity: 0.65, fontFamily: "var(--font-mono)", fontSize: 11 }}>
                              {item.module}
                            </span>
                          </summary>
                          <div className="ah-step-body">
                            <pre className="ah-step-pre">
                              {Object.keys(item.context || {}).length > 0 &&
                                JSON.stringify(item.context, null, 2)}
                              {item.exception ? `\n\n[Traceback]\n${item.exception}` : ""}
                            </pre>
                          </div>
                        </details>
                      )}
                    </div>
                  );
                })}
              </div>
            )}
          </div>
        </div>
      </div>
    </main>
  );
}
