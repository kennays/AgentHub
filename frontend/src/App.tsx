import { useEffect, useState } from "react";
import {
  Blocks,
  BookOpen,
  MessageSquare,
  Moon,
  RefreshCw,
  ScrollText,
  Settings,
  ShieldAlert,
  Sun,
} from "lucide-react";
import { hubApi } from "./api/client";
import type { OverviewStats } from "./api/types";
import { ExtensionsView } from "./views/ExtensionsView";
import { LogsView } from "./views/LogsView";
import { MemoriesView } from "./views/MemoriesView";
import { PreferencesView } from "./views/PreferencesView";
import { SessionsView } from "./views/SessionsView";
import { SystemArchView } from "./views/SystemArchView";

type TabId = "sessions" | "memories" | "extensions" | "preferences" | "system" | "logs";

export function App() {
  const [tab, setTab] = useState<TabId>("sessions");
  const [theme, setTheme] = useState<"dark" | "light">("dark");
  const [overview, setOverview] = useState<OverviewStats | null>(null);
  const [reindexing, setReindexing] = useState<boolean>(false);
  const [toast, setToast] = useState<string>("");

  const showToast = (msg: string) => {
    setToast(msg);
    window.clearTimeout((window as unknown as { __t?: number }).__t);
    (window as unknown as { __t?: number }).__t = window.setTimeout(() => setToast(""), 3200);
  };

  const loadOverview = () => {
    hubApi.getOverview().then(setOverview).catch(() => {});
  };

  useEffect(() => {
    document.documentElement.setAttribute("data-theme", theme);
  }, [theme]);

  useEffect(() => {
    loadOverview();
    const timer = setTimeout(loadOverview, 2000);
    return () => clearTimeout(timer);
  }, []);

  const handleReindex = async () => {
    setReindexing(true);
    try {
      const res = await hubApi.reindex();
      showToast(
        `扫描完成: Codex ${res.indexed.codex} · Claude ${res.indexed.claude} · Antigravity ${res.indexed.antigravity}`,
      );
      loadOverview();
    } catch (e: unknown) {
      showToast(`扫描失败: ${(e as Error).message}`);
    } finally {
      setReindexing(false);
    }
  };

  return (
    <div className="workbench">
      <div className="workbench-main">
        {/* SessionView-style Left Activity Bar */}
        <nav className="activity-bar">
          <button
            className={`activity-btn ${tab === "sessions" ? "active" : ""}`}
            title="会话中心与跨厂商迁移"
            onClick={() => setTab("sessions")}
          >
            <MessageSquare size={19} />
          </button>
          <button
            className={`activity-btn ${tab === "memories" ? "active" : ""}`}
            title="三家本地记忆管理"
            onClick={() => setTab("memories")}
          >
            <BookOpen size={19} />
          </button>
          <button
            className={`activity-btn ${tab === "extensions" ? "active" : ""}`}
            title="Skills / Plugins / MCP 管理"
            onClick={() => setTab("extensions")}
          >
            <Blocks size={19} />
          </button>
          <button
            className={`activity-btn ${tab === "preferences" ? "active" : ""}`}
            title="个人偏好与全局指令同步"
            onClick={() => setTab("preferences")}
          >
            <Settings size={19} />
          </button>
          <button
            className={`activity-btn ${tab === "system" ? "active" : ""}`}
            title="厂商版本兼容监控 · 多机云预留 · 迁移记录"
            onClick={() => setTab("system")}
          >
            <ShieldAlert size={19} />
          </button>
          <button
            className={`activity-btn ${tab === "logs" ? "active" : ""}`}
            title="结构化日志与系统诊断中心 (Trace / 脱敏导出)"
            onClick={() => setTab("logs")}
          >
            <ScrollText size={19} />
          </button>

          <div className="activity-spacer" />

          <button
            className="activity-btn"
            title={reindexing ? "扫描中..." : "重新扫描本地会话"}
            onClick={handleReindex}
          >
            <RefreshCw size={17} className={reindexing ? "spin" : ""} />
          </button>
          <button
            className="activity-btn"
            title="切换深色 / 浅色主题 (SessionView 主题)"
            onClick={() => setTheme((t) => (t === "dark" ? "light" : "dark"))}
          >
            {theme === "dark" ? <Sun size={17} /> : <Moon size={17} />}
          </button>
        </nav>

        {tab === "sessions" && (
          <SessionsView
            projects={overview?.projects || []}
            onToast={showToast}
            onMigrated={loadOverview}
          />
        )}
        {tab === "memories" && <MemoriesView onToast={showToast} />}
        {tab === "extensions" && <ExtensionsView onToast={showToast} />}
        {tab === "preferences" && <PreferencesView onToast={showToast} />}
        {tab === "system" && <SystemArchView onToast={showToast} />}
        {tab === "logs" && <LogsView onToast={showToast} />}
      </div>

      {/* Bottom IDE Status Bar */}
      <footer className="statusbar">
        <div style={{ display: "flex", gap: 14 }}>
          <strong>AgentHub Desktop</strong>
          {overview && (
            <span>
              会话 {overview.total_sessions} (Codex {overview.sessions_by_vendor.codex || 0} / Claude{" "}
              {overview.sessions_by_vendor.claude || 0} / Antigravity{" "}
              {overview.sessions_by_vendor.antigravity || 0}) · 记忆 {overview.memories_count} · Skill{" "}
              {overview.skills_count} · MCP {overview.mcp_count}
            </span>
          )}
        </div>
        <div style={{ display: "flex", gap: 14, alignItems: "center" }}>
          <span
            style={{ cursor: "pointer", textDecoration: "underline" }}
            title="打开结构化日志与诊断中心"
            onClick={() => setTab("logs")}
          >
            📋 日志与诊断中心
          </span>
          <span>UI: React + Vite (SessionView Theme · {theme})</span>
        </div>
      </footer>

      {toast && (
        <div
          style={{
            position: "fixed",
            bottom: 36,
            right: 20,
            background: "var(--accent)",
            color: "#fff",
            padding: "9px 15px",
            borderRadius: 8,
            fontSize: 12.5,
            boxShadow: "var(--shadow-3)",
            zIndex: 200,
          }}
        >
          {toast}
        </div>
      )}
    </div>
  );
}
