import { useEffect, useState } from "react";
import { Download, Pause, Play, RefreshCw, ScrollText, Trash2 } from "lucide-react";
import { hubApi } from "../api/client";
import type { LogEntry, LogLevel, LogStats } from "../api/types";
import { VendorBadge } from "../components/VendorBadge";

const LOGGER_MODULES = [
  { key: "", label: "全部模块" },
  { key: "agenthub.api", label: "HTTP 接口层 (api)" },
  { key: "agenthub.hub", label: "核心调度 (hub)" },
  { key: "agenthub.adapter.codex", label: "Codex 适配层" },
  { key: "agenthub.adapter.claude", label: "Claude 适配层" },
  { key: "agenthub.adapter.antigravity", label: "Antigravity 适配层" },
  { key: "agenthub.frontend", label: "前端 UI 异常" },
  { key: "agenthub.schema_drift", label: "Schema 漂移监控" },
  { key: "agenthub.command_bus", label: "远程指令总线" },
];

function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

function levelBadgeStyle(level: string): { background: string; color: string; border: string } {
  switch (level.toUpperCase()) {
    case "ERROR":
    case "CRITICAL":
      return {
        background: "rgba(239, 68, 68, 0.14)",
        color: "#f87171",
        border: "1px solid rgba(239, 68, 68, 0.35)",
      };
    case "WARNING":
      return {
        background: "rgba(245, 158, 11, 0.14)",
        color: "#fbbf24",
        border: "1px solid rgba(245, 158, 11, 0.35)",
      };
    case "DEBUG":
      return {
        background: "rgba(148, 163, 184, 0.14)",
        color: "var(--text-secondary)",
        border: "1px solid var(--border)",
      };
    default:
      return {
        background: "rgba(59, 130, 246, 0.14)",
        color: "#60a5fa",
        border: "1px solid rgba(59, 130, 246, 0.35)",
      };
  }
}

export function LogsView({ onToast }: { onToast: (msg: string) => void }) {
  const [stats, setStats] = useState<LogStats | null>(null);
  const [entries, setEntries] = useState<LogEntry[]>([]);
  const [levelFilter, setLevelFilter] = useState<string>("ALL");
  const [moduleFilter, setModuleFilter] = useState<string>("");
  const [vendorFilter, setVendorFilter] = useState<string>("all");
  const [traceFilter, setTraceFilter] = useState<string>("");
  const [query, setQuery] = useState<string>("");
  const [source, setSource] = useState<"memory" | "file">("memory");
  const [autoRefresh, setAutoRefresh] = useState<boolean>(true);
  const [loading, setLoading] = useState<boolean>(false);

  const fetchLogs = async () => {
    setLoading(true);
    try {
      const res = await hubApi.getLogs({
        level: levelFilter,
        logger_prefix: moduleFilter,
        vendor: vendorFilter,
        q: query,
        trace_id: traceFilter,
        limit: 250,
        source,
      });
      setStats(res.stats);
      setEntries(res.entries);
    } catch (e: unknown) {
      onToast(`读取日志失败: ${(e as Error).message}`);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    fetchLogs();
  }, [levelFilter, moduleFilter, vendorFilter, traceFilter, source]);

  useEffect(() => {
    const t = setTimeout(fetchLogs, 220);
    return () => clearTimeout(t);
  }, [query]);

  useEffect(() => {
    if (!autoRefresh) return;
    const timer = setInterval(fetchLogs, 2800);
    return () => clearInterval(timer);
  }, [autoRefresh, levelFilter, moduleFilter, vendorFilter, traceFilter, query, source]);

  const handleLevelChange = async (nextLevel: LogLevel) => {
    try {
      const res = await hubApi.setLogLevel(nextLevel);
      setStats(res.stats);
      onToast(`运行期日志级别已动态切换为 ${res.level}`);
      fetchLogs();
    } catch (e: unknown) {
      onToast(`切换日志级别失败: ${(e as Error).message}`);
    }
  };

  const handleClearMemory = async () => {
    try {
      const res = await hubApi.clearLogs();
      setStats(res.stats);
      if (source === "memory") setEntries([]);
      onToast("已清空内存实时缓冲（磁盘持久化日志文件已保留）");
    } catch (e: unknown) {
      onToast(`清空失败: ${(e as Error).message}`);
    }
  };

  return (
    <main className="editor-pane">
      <header className="editor-header" style={{ justifyContent: "space-between", flexWrap: "wrap", gap: 10 }}>
        <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
          <ScrollText size={16} />
          <strong>📋 结构化日志与系统诊断中心 (Trace 追踪 · 自动脱敏 · 滚动落盘)</strong>
        </div>
        <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
          <button
            className={`ctrl-btn ${autoRefresh ? "ctrl-btn-primary" : ""}`}
            onClick={() => setAutoRefresh((v) => !v)}
            title="每 2.8 秒自动拉取最新日志"
          >
            {autoRefresh ? <Pause size={13} /> : <Play size={13} />}
            <span>{autoRefresh ? "实时追踪中" : "已暂停追踪"}</span>
          </button>
          <button className="ctrl-btn" onClick={fetchLogs}>
            <RefreshCw size={13} className={loading ? "spin" : ""} /> 刷新
          </button>
          <button className="ctrl-btn" onClick={handleClearMemory}>
            <Trash2 size={13} /> 清空内存视图
          </button>
          <a
            className="ctrl-btn ctrl-btn-primary"
            href={hubApi.diagnosticExportUrl()}
            download
            style={{ textDecoration: "none" }}
          >
            <Download size={13} /> 导出脱敏诊断包 (.zip)
          </a>
        </div>
      </header>

      <div className="editor-scroll" style={{ display: "flex", flexDirection: "column", gap: 14 }}>
        {/* 1. Stats & Persistent Files Overview */}
        {stats && (
          <div className="hub-card" style={{ gap: 10 }}>
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", flexWrap: "wrap", gap: 10 }}>
              <div style={{ fontSize: 12, color: "var(--text-secondary)" }}>
                持久化日志目录: <code>{stats.log_dir}</code>（敏感 Key / Token 写入前已自动脱敏为{" "}
                <code>***REDACTED***</code>）
              </div>
              <div style={{ display: "flex", alignItems: "center", gap: 6, fontSize: 12 }}>
                <span>动态采集级别:</span>
                {(["DEBUG", "INFO", "WARNING", "ERROR"] as LogLevel[]).map((lvl) => (
                  <button
                    key={lvl}
                    type="button"
                    className={`pill ${stats.level === lvl ? "pill-active" : ""}`}
                    onClick={() => handleLevelChange(lvl)}
                  >
                    {lvl}
                  </button>
                ))}
              </div>
            </div>

            <div style={{ display: "flex", flexWrap: "wrap", gap: 8, fontSize: 12 }}>
              <span className="vbadge vbadge-neutral">INFO: {stats.counts.INFO || 0}</span>
              <span className="vbadge vbadge-neutral">WARNING: {stats.counts.WARNING || 0}</span>
              <span className="vbadge vbadge-neutral">ERROR: {stats.counts.ERROR || 0}</span>
              <span className="vbadge vbadge-neutral">DEBUG: {stats.counts.DEBUG || 0}</span>
              {stats.files.map((f) => (
                <span
                  key={f.name}
                  className="vbadge vbadge-neutral"
                  title={f.path}
                  style={{ fontFamily: "var(--font-mono)" }}
                >
                  📄 {f.name} ({formatBytes(f.size_bytes)})
                </span>
              ))}
            </div>
          </div>
        )}

        {/* 2. Multi-dimensional Filter Bar */}
        <div
          className="hub-card"
          style={{
            display: "flex",
            flexDirection: "row",
            flexWrap: "wrap",
            gap: 8,
            alignItems: "center",
            padding: "10px 12px",
          }}
        >
          <select
            className="ctrl-select"
            value={source}
            onChange={(e) => setSource(e.target.value as "memory" | "file")}
          >
            <option value="memory">内存实时缓冲 (最快)</option>
            <option value="file">磁盘历史 JSONL (跨重启)</option>
          </select>

          <select
            className="ctrl-select"
            value={levelFilter}
            onChange={(e) => setLevelFilter(e.target.value)}
          >
            <option value="ALL">全部级别 (ALL)</option>
            <option value="DEBUG">DEBUG 及以上</option>
            <option value="INFO">INFO 及以上</option>
            <option value="WARNING">WARNING 及以上</option>
            <option value="ERROR">仅 ERROR 异常</option>
          </select>

          <select
            className="ctrl-select"
            value={moduleFilter}
            onChange={(e) => setModuleFilter(e.target.value)}
          >
            {LOGGER_MODULES.map((m) => (
              <option key={m.key} value={m.key}>
                {m.label}
              </option>
            ))}
          </select>

          <select
            className="ctrl-select"
            value={vendorFilter}
            onChange={(e) => setVendorFilter(e.target.value)}
          >
            <option value="all">全部厂商</option>
            <option value="codex">Codex</option>
            <option value="claude">Claude Code</option>
            <option value="antigravity">Antigravity</option>
          </select>

          <input
            className="ctrl-input"
            style={{ flex: 1, minWidth: 200 }}
            placeholder="搜索日志内容 / 事件名 / 错误信息 / 上下文 JSON..."
            value={query}
            onChange={(e) => setQuery(e.target.value)}
          />

          {traceFilter && (
            <button
              className="pill pill-active"
              onClick={() => setTraceFilter("")}
              title="点击清除 Trace 链路过滤"
            >
              链路: {traceFilter} ✕
            </button>
          )}
        </div>

        {/* 3. Structured Log Stream */}
        <div className="hub-card" style={{ padding: 0, overflow: "hidden" }}>
          {entries.length === 0 ? (
            <div style={{ padding: 24, textAlign: "center", fontSize: 12.5, color: "var(--text-tertiary)" }}>
              当前过滤条件下暂无日志记录
            </div>
          ) : (
            <div style={{ display: "flex", flexDirection: "column" }}>
              {entries.map((item, idx) => {
                const hasDetails =
                  Object.keys(item.context || {}).length > 0 || Boolean(item.exception);
                const badgeCss = levelBadgeStyle(item.level);
                const timePart = item.timestamp.replace("T", " ").replace("Z", "");

                return (
                  <div
                    key={`${item.seq || idx}-${item.timestamp}`}
                    style={{
                      borderTop: idx === 0 ? "none" : "1px solid var(--border-subtle)",
                      padding: "8px 12px",
                      fontSize: 12,
                      display: "flex",
                      flexDirection: "column",
                      gap: 5,
                    }}
                  >
                    <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                      <span
                        style={{
                          fontFamily: "var(--font-mono)",
                          fontSize: 11,
                          color: "var(--text-tertiary)",
                        }}
                      >
                        {timePart}
                      </span>

                      <span
                        style={{
                          ...badgeCss,
                          padding: "1px 6px",
                          borderRadius: 4,
                          fontSize: 10.5,
                          fontWeight: 700,
                          fontFamily: "var(--font-mono)",
                        }}
                      >
                        {item.level}
                      </span>

                      <code style={{ fontSize: 11, color: "var(--text-secondary)" }}>
                        {item.logger}
                      </code>

                      {item.vendor && (
                        <VendorBadge
                          vendor={item.vendor}
                        />
                      )}

                      {item.surface && (
                        <span className="vbadge vbadge-neutral">surface:{item.surface}</span>
                      )}

                      {item.event && (
                        <code
                          style={{
                            fontSize: 11,
                            padding: "1px 6px",
                            borderRadius: 4,
                            background: "var(--code-bg)",
                          }}
                        >
                          {item.event}
                        </code>
                      )}

                      {item.duration_ms != null && (
                        <span style={{ fontSize: 11, color: "var(--text-tertiary)", fontFamily: "var(--font-mono)" }}>
                          ⏱ {item.duration_ms}ms
                        </span>
                      )}

                      {item.trace_id && (
                        <button
                          type="button"
                          className="vbadge vbadge-neutral"
                          style={{
                            marginLeft: "auto",
                            cursor: "pointer",
                            fontFamily: "var(--font-mono)",
                          }}
                          title="点击仅筛选该请求链路 (Trace ID) 的全栈日志"
                          onClick={() =>
                            setTraceFilter((cur) => (cur === item.trace_id ? "" : item.trace_id))
                          }
                        >
                          #{item.trace_id}
                        </button>
                      )}
                    </div>

                    <div style={{ color: "var(--text-primary)", wordBreak: "break-word", lineHeight: 1.45 }}>
                      {item.message}
                    </div>

                    {hasDetails && (
                      <details className="sv-fold" style={{ marginTop: 2 }}>
                        <summary style={{ fontSize: 11.5 }}>
                          <span>
                            {item.exception ? "查看异常堆栈与结构化上下文" : "查看结构化上下文 (context)"}
                          </span>
                          <span style={{ marginLeft: "auto", opacity: 0.6 }}>{item.module}</span>
                        </summary>
                        <div className="sv-fold-body" style={{ fontSize: 11.5 }}>
                          {Object.keys(item.context || {}).length > 0 &&
                            JSON.stringify(item.context, null, 2)}
                          {item.exception ? `\n\n[Traceback]\n${item.exception}` : ""}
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
    </main>
  );
}
