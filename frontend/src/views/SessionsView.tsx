import { useEffect, useMemo, useState } from "react";
import { ArrowRightLeft, Brain, Download, Folder, Terminal, Wrench } from "lucide-react";
import { hubApi } from "../api/client";
import type {
  IREvent,
  MediaBlock,
  MigrationResult,
  SessionDetail,
  SessionSummary,
  TargetSurface,
  Vendor,
} from "../api/types";
import { MarkdownRenderer } from "../components/MarkdownRenderer";
import { formatShortTime, VENDOR_NAMES, VendorBadge } from "../components/VendorBadge";

export function SessionsView({
  projects,
  onToast,
  onMigrated,
}: {
  projects: string[];
  onToast: (msg: string) => void;
  onMigrated: () => void;
}) {
  const [vendor, setVendor] = useState<string>("all");
  const [project, setProject] = useState<string>("");
  const [query, setQuery] = useState<string>("");
  const [includeSubagents, setIncludeSubagents] = useState<boolean>(false);

  const [sessions, setSessions] = useState<SessionSummary[]>([]);
  const [selected, setSelected] = useState<SessionDetail | null>(null);
  const [loadingDetail, setLoadingDetail] = useState<boolean>(false);

  const [showThinking, setShowThinking] = useState<boolean>(true);
  const [showTools, setShowTools] = useState<boolean>(true);

  // Cross-vendor migration modal state
  const [migOpen, setMigOpen] = useState<boolean>(false);
  const [migTarget, setMigTarget] = useState<Vendor>("claude");
  const [migSurface, setMigSurface] = useState<TargetSurface>("both");
  const [migCwd, setMigCwd] = useState<string>("");
  const [migTitle, setMigTitle] = useState<string>("");
  const [migKeepThinking, setMigKeepThinking] = useState<boolean>(true);
  const [migTransTools, setMigTransTools] = useState<boolean>(true);
  const [migBusy, setMigBusy] = useState<boolean>(false);
  const [migResult, setMigResult] = useState<MigrationResult | null>(null);

  useEffect(() => {
    const t = setTimeout(() => {
      hubApi
        .listSessions({ vendor, project, q: query, include_subagents: includeSubagents })
        .then(setSessions)
        .catch((err) => onToast(`会话加载失败: ${err.message}`));
    }, 160);
    return () => clearTimeout(t);
  }, [vendor, project, query, includeSubagents]);

  const handleSelectSession = async (s: SessionSummary) => {
    setLoadingDetail(true);
    try {
      const detail = await hubApi.getSession(s.vendor, s.id);
      setSelected(detail);
    } catch (e: unknown) {
      onToast(`读取会话详情失败: ${(e as Error).message}`);
    } finally {
      setLoadingDetail(false);
    }
  };

  const buildDefaultMigTitle = (src: Vendor, dst: Vendor, rawTitle: string) =>
    `[${VENDOR_NAMES[src]}→${VENDOR_NAMES[dst]}] ${rawTitle}`;

  const resolveMediaSrc = (m: MediaBlock) => {
    if (m.asset_id) return hubApi.mediaAssetUrl(m.asset_id);
    if (m.data_url) return m.data_url;
    if (m.remote_url) return m.remote_url;
    if (m.extra_fields?.missing_on_disk) return "";
    return m.local_path ? hubApi.localMediaUrl(m.local_path) : "";
  };

  const renderMediaItem = (m: MediaBlock, idx: number) => {
    const src = resolveMediaSrc(m);
    if (src) {
      return <img key={idx} className="sv-media-img" src={src} alt={m.filename || "media"} />;
    }
    if (m.extra_fields?.missing_on_disk) {
      return (
        <div
          key={idx}
          style={{
            fontSize: 11.5,
            color: "var(--text-tertiary)",
            padding: "4px 8px",
            margin: "4px 0",
            border: "1px dashed var(--border)",
            borderRadius: 6,
          }}
        >
          🖼️ 原客户端临时图片已被系统清理: {m.filename || m.local_path}
        </div>
      );
    }
    return null;
  };

  const openMigrateDialog = () => {
    if (!selected) return;
    const crossVendors = (["codex", "claude", "antigravity"] as Vendor[]).filter(
      (v) => v !== selected.vendor,
    );
    const firstTarget = crossVendors[0];
    setMigTarget(firstTarget);
    setMigSurface("both");
    setMigCwd((selected.project_path || "").replace(/\//g, "\\"));
    setMigTitle(buildDefaultMigTitle(selected.vendor, firstTarget, selected.title));
    setMigResult(null);
    setMigOpen(true);
  };

  const submitMigration = async () => {
    if (!selected) return;
    setMigBusy(true);
    try {
      const res = await hubApi.migrateSession({
        source_vendor: selected.vendor,
        source_session_id: selected.id,
        target_vendor: migTarget,
        target_surface: migSurface,
        target_cwd: migCwd.trim() || null,
        preserve_thinking: migKeepThinking,
        translate_tools: migTransTools,
        custom_title: migTitle.trim() || null,
      });
      setMigResult(res);
      onToast(`已跨厂商迁移至 ${VENDOR_NAMES[res.target_vendor]}！`);
      onMigrated();
    } catch (e: unknown) {
      onToast(`迁移失败: ${(e as Error).message}`);
    } finally {
      setMigBusy(false);
    }
  };

  // Pair tool_call and tool_result into SessionView-style MergedToolRow
  const timelineItems = useMemo(() => {
    if (!selected) return [];
    const resMap = new Map<string, { ev: IREvent; idx: number }>();
    const consumed = new Set<number>();
    selected.events.forEach((ev, idx) => {
      if (ev.kind === "tool_result" && ev.tool_call_id && !resMap.has(ev.tool_call_id)) {
        resMap.set(ev.tool_call_id, { ev, idx });
      }
    });
    const out: Array<{ ev: IREvent; pairedResult?: IREvent }> = [];
    selected.events.forEach((ev, idx) => {
      if (consumed.has(idx)) return;
      if (ev.kind === "tool_call" && ev.tool_call_id && resMap.has(ev.tool_call_id)) {
        const pair = resMap.get(ev.tool_call_id)!;
        consumed.add(pair.idx);
        out.push({ ev, pairedResult: pair.ev });
      } else {
        out.push({ ev });
      }
    });
    return out;
  }, [selected]);

  return (
    <>
      <aside className="explorer-pane">
        <div className="explorer-header">
          <input
            className="ctrl-input"
            placeholder="全文搜索对话 / 思考链 / 工具参数..."
            value={query}
            onChange={(e) => setQuery(e.target.value)}
          />
          <div className="pill-row">
            {[
              { key: "all", label: "全部" },
              { key: "codex", label: "Codex" },
              { key: "claude", label: "Claude" },
              { key: "antigravity", label: "Antigravity" },
            ].map((p) => (
              <button
                key={p.key}
                className={`pill-btn ${vendor === p.key ? "active" : ""}`}
                onClick={() => setVendor(p.key)}
              >
                {p.label}
              </button>
            ))}
          </div>
          <div style={{ display: "flex", gap: 6, alignItems: "center" }}>
            <select
              className="ctrl-select"
              style={{ flex: 1 }}
              value={project}
              onChange={(e) => setProject(e.target.value)}
            >
              <option value="">全部项目 ({sessions.length})</option>
              {projects.map((p) => (
                <option key={p} value={p}>
                  {p}
                </option>
              ))}
            </select>
            <label style={{ fontSize: 11.5, color: "var(--text-tertiary)", cursor: "pointer" }}>
              <input
                type="checkbox"
                checked={includeSubagents}
                onChange={(e) => setIncludeSubagents(e.target.checked)}
              />{" "}
              子Agent
            </label>
          </div>
        </div>

        <div className="explorer-list">
          {sessions.map((s) => {
            const isActive = selected?.id === s.id && selected?.vendor === s.vendor;
            return (
              <div
                key={`${s.vendor}:${s.id}`}
                className={`session-item ${isActive ? "active" : ""}`}
                onClick={() => handleSelectSession(s)}
              >
                <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                  <VendorBadge vendor={s.vendor} />
                  <span style={{ fontSize: 11, color: "var(--text-tertiary)" }}>
                    {formatShortTime(s.updated_at)}
                  </span>
                </div>
                <div className="session-item-title" title={s.title}>
                  {s.title}
                </div>
                <div className="session-item-meta">
                  <span style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                    <Folder size={11} style={{ verticalAlign: "-1px", marginRight: 3 }} />
                    {s.project_name || "未绑定"}
                  </span>
                  <span style={{ flexShrink: 0 }}>
                    💬{s.message_count} 💭{s.thinking_count} 🔧{s.tool_call_count}
                    {s.compaction_count > 0 ? " 🗜️" : ""}
                  </span>
                </div>
              </div>
            );
          })}
          {sessions.length === 0 && (
            <div style={{ padding: 24, textAlign: "center", color: "var(--text-tertiary)" }}>
              未找到匹配会话
            </div>
          )}
        </div>
      </aside>

      <main className="editor-pane">
        {!selected && !loadingDetail && (
          <div style={{ margin: "auto", textAlign: "center", color: "var(--text-tertiary)" }}>
            <p style={{ fontSize: 15, fontWeight: 600, color: "var(--text-secondary)" }}>
              选择左侧任意本地对话查看完整上下文
            </p>
            <p style={{ fontSize: 12.5 }}>
              支持思考过程、合并工具调用、公式/图片渲染、多格式导出与严格跨厂商上下文迁移
            </p>
          </div>
        )}
        {loadingDetail && (
          <div style={{ margin: "auto", color: "var(--text-tertiary)" }}>正在加载完整上下文...</div>
        )}
        {selected && !loadingDetail && (
          <>
            <header className="editor-header">
              <div style={{ minWidth: 0, flex: 1 }}>
                <div style={{ display: "flex", alignItems: "center", gap: 8, marginBottom: 4 }}>
                  <VendorBadge vendor={selected.vendor} />
                  <strong style={{ fontSize: 15, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                    {selected.title}
                  </strong>
                </div>
                <div style={{ fontSize: 11.5, color: "var(--text-tertiary)", display: "flex", gap: 12, flexWrap: "wrap" }}>
                  <span>📁 {selected.project_path || "未绑定目录"}</span>
                  {selected.git_branch && <span>🌿 {selected.git_branch}</span>}
                  {selected.model && <span>🧠 {selected.model}</span>}
                  <span>存储通道: {selected.storage_channel}</span>
                  {selected.token_usage.input_tokens > 0 && (
                    <span>
                      Tokens: 入 {selected.token_usage.input_tokens.toLocaleString()} / 出{" "}
                      {selected.token_usage.output_tokens.toLocaleString()}
                    </span>
                  )}
                  {selected.token_usage.total_cost_usd != null && (
                    <span>Cost: ${selected.token_usage.total_cost_usd}</span>
                  )}
                </div>
              </div>

              <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
                <button className="ctrl-btn" onClick={() => setShowThinking((v) => !v)}>
                  <Brain size={13} /> {showThinking ? "隐藏思考" : "显示思考"} ({selected.thinking_count})
                </button>
                <button className="ctrl-btn" onClick={() => setShowTools((v) => !v)}>
                  <Wrench size={13} /> {showTools ? "隐藏工具" : "显示工具"} ({selected.tool_call_count})
                </button>
                <a
                  className="ctrl-btn"
                  href={hubApi.exportUrl(selected.vendor, selected.id, "md")}
                  target="_blank"
                  rel="noreferrer"
                >
                  <Download size={13} /> MD
                </a>
                <a
                  className="ctrl-btn"
                  href={hubApi.exportUrl(selected.vendor, selected.id, "zip")}
                  target="_blank"
                  rel="noreferrer"
                >
                  <Download size={13} /> ZIP包
                </a>
                <button className="ctrl-btn ctrl-btn-primary" onClick={openMigrateDialog}>
                  <ArrowRightLeft size={13} /> 跨厂商迁移
                </button>
              </div>
            </header>

            <div className="editor-scroll">
              <div className="timeline-container">
                {timelineItems.map(({ ev, pairedResult }) => {
                  if (ev.kind === "compaction") {
                    return (
                      <div key={ev.index} className="sv-compaction-banner">
                        <strong style={{ color: "var(--warning-amber)" }}>
                          🗜️ 上下文压缩节点 {formatShortTime(ev.timestamp)}
                        </strong>
                        <div style={{ marginTop: 4, whiteSpace: "pre-wrap", color: "var(--text-secondary)" }}>
                          {ev.text || "Context compacted"}
                        </div>
                      </div>
                    );
                  }

                  if (ev.kind === "thinking") {
                    if (!showThinking || !ev.text) return null;
                    return (
                      <details key={ev.index} className="sv-fold">
                        <summary>
                          <Brain size={13} />
                          <span>思考过程</span>
                          <span style={{ opacity: 0.65 }}>({ev.text.length} 字)</span>
                        </summary>
                        <div className="sv-fold-body">{ev.text}</div>
                      </details>
                    );
                  }

                  if (ev.kind === "tool_call") {
                    if (!showTools) return null;
                    const inputText =
                      typeof ev.tool_input === "object"
                        ? JSON.stringify(ev.tool_input, null, 2)
                        : String(ev.tool_input || "");
                    const isErr = ev.is_error || pairedResult?.is_error;
                    return (
                      <details key={ev.index} className="sv-fold">
                        <summary>
                          <Terminal size={13} />
                          <code>{ev.tool_name}</code>
                          {ev.canonical_tool && (
                            <span className="vbadge vbadge-neutral">{ev.canonical_tool}</span>
                          )}
                          <span
                            style={{
                              marginLeft: "auto",
                              color: isErr ? "var(--danger)" : "var(--success)",
                              fontWeight: 600,
                            }}
                          >
                            {isErr ? "Error" : "OK"}
                          </span>
                        </summary>
                        <div className="sv-fold-body">
                          {`[参数]\n${inputText}`}
                          {pairedResult ? `\n\n[返回结果]\n${pairedResult.text || "(空)"}` : ""}
                          {pairedResult?.media?.map((m, mi) => renderMediaItem(m, mi))}
                        </div>
                      </details>
                    );
                  }

                  if (ev.kind === "tool_result") {
                    if (!showTools) return null;
                    return (
                      <details key={ev.index} className="sv-fold">
                        <summary>
                          <Wrench size={13} />
                          <span>工具返回: {ev.tool_name || ev.tool_call_id}</span>
                        </summary>
                        <div className="sv-fold-body">
                          {ev.text}
                          {ev.media.map((m, mi) => renderMediaItem(m, mi))}
                        </div>
                      </details>
                    );
                  }

                  if (ev.kind === "extension") {
                    return (
                      <details key={ev.index} className="sv-fold">
                        <summary>
                          <span className="vbadge vbadge-neutral">🆕 厂商新版扩展字段块</span>
                          <span>{ev.text?.slice(0, 80)}</span>
                        </summary>
                        <div className="sv-fold-body">
                          {JSON.stringify(ev.extra_fields, null, 2)}
                        </div>
                      </details>
                    );
                  }

                  const isUser = ev.role === "user";
                  return (
                    <div
                      key={ev.index}
                      className={`sv-bubble ${isUser ? "sv-bubble-user" : ""}`}
                    >
                      <div className="sv-bubble-head">
                        <strong style={{ color: "var(--text-primary)" }}>
                          {isUser ? "👤 User" : ev.role === "assistant" ? "🤖 Assistant" : "⚙️ System"}
                        </strong>
                        <span>{formatShortTime(ev.timestamp)}</span>
                      </div>
                      {ev.media.map((m, mi) => renderMediaItem(m, mi))}
                      <MarkdownRenderer content={ev.text || ""} />
                    </div>
                  );
                })}
              </div>
            </div>
          </>
        )}
      </main>

      {migOpen && selected && (
        <div className="modal-overlay" onClick={() => setMigOpen(false)}>
          <div className="modal-box" onClick={(e) => e.stopPropagation()}>
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
              <strong style={{ fontSize: 16 }}>🚀 跨厂商全量上下文迁移</strong>
              <button className="ctrl-btn" onClick={() => setMigOpen(false)}>
                ✕
              </button>
            </div>
            <div style={{ fontSize: 12, color: "var(--text-secondary)" }}>
              源平台: <VendorBadge vendor={selected.vendor} /> <b>{selected.title}</b>
            </div>

            <label style={{ fontSize: 12, fontWeight: 600 }}>目标平台（严格仅跨厂商迁移）</label>
            <select
              className="ctrl-select"
              value={migTarget}
              onChange={(e) => {
                const nextTarget = e.target.value as Vendor;
                const prevAuto = buildDefaultMigTitle(selected.vendor, migTarget, selected.title);
                setMigTarget(nextTarget);
                if (!migTitle.trim() || migTitle === prevAuto) {
                  setMigTitle(buildDefaultMigTitle(selected.vendor, nextTarget, selected.title));
                }
              }}
            >
              {(["codex", "claude", "antigravity"] as Vendor[])
                .filter((v) => v !== selected.vendor)
                .map((v) => (
                  <option key={v} value={v}>
                    {VENDOR_NAMES[v]}
                  </option>
                ))}
            </select>

            <label style={{ fontSize: 12, fontWeight: 600 }}>同步目标端（默认全部同步）</label>
            <div className="pill-row" style={{ gap: 8 }}>
              {(
                [
                  { key: "both", label: "全部同步 (桌面端 + CLI)" },
                  { key: "desktop", label: "仅桌面端 (Desktop)" },
                  { key: "cli", label: "仅命令行 (CLI)" },
                ] as Array<{ key: TargetSurface; label: string }>
              ).map((opt) => (
                <button
                  key={opt.key}
                  type="button"
                  className={`pill ${migSurface === opt.key ? "pill-active" : ""}`}
                  style={{ flex: 1, padding: "6px 10px", textAlign: "center" }}
                  onClick={() => setMigSurface(opt.key)}
                >
                  {opt.label}
                </button>
              ))}
            </div>
            <div style={{ fontSize: 11.5, color: "var(--text-secondary)", marginTop: -4 }}>
              {migSurface === "both" && "同时写入底层会话文件、CLI 恢复索引及桌面端本地 SQLite/搜索目录。"}
              {migSurface === "desktop" && "仅注册桌面客户端侧边栏目录、搜索库与 UI 投影，不写入 CLI 历史索引。"}
              {migSurface === "cli" && "仅生成命令行 resume 会话文件与 CLI 索引，不改动桌面端本地数据库。"}
            </div>

            <label style={{ fontSize: 12, fontWeight: 600 }}>目标工作区路径 (cwd，可选)</label>
            <input
              className="ctrl-input"
              value={migCwd}
              onChange={(e) => setMigCwd(e.target.value)}
              placeholder="留空将归入目标平台默认临时空间，或输入如 D:\UnitopAgent 归入对应项目"
            />

            <label style={{ fontSize: 12, fontWeight: 600 }}>迁移后会话标题</label>
            <input
              className="ctrl-input"
              value={migTitle}
              onChange={(e) => setMigTitle(e.target.value)}
            />

            <div style={{ display: "flex", gap: 16, fontSize: 12.5 }}>
              <label style={{ cursor: "pointer" }}>
                <input
                  type="checkbox"
                  checked={migKeepThinking}
                  onChange={(e) => setMigKeepThinking(e.target.checked)}
                />{" "}
                保留思考过程 (&lt;thinking&gt;)
              </label>
              <label style={{ cursor: "pointer" }}>
                <input
                  type="checkbox"
                  checked={migTransTools}
                  onChange={(e) => setMigTransTools(e.target.checked)}
                />{" "}
                转换目标平台工具名与参数习惯
              </label>
            </div>

            {migResult && (
              <div
                style={{
                  background: "var(--code-bg)",
                  border: "1px solid var(--success)",
                  borderRadius: 8,
                  padding: 12,
                  fontSize: 12,
                }}
              >
                <div style={{ color: "var(--success)", fontWeight: 700, marginBottom: 4 }}>
                  ✅ 迁移完成（已同步至：
                  {(migResult.target_surface || "both") === "both"
                    ? "桌面端 + CLI"
                    : migResult.target_surface === "desktop"
                      ? "仅桌面端"
                      : "仅命令行 CLI"}
                  ）！事件 {migResult.events_migrated} · 思考 {migResult.thinking_blocks_migrated} · 工具转换{" "}
                  {migResult.tool_calls_translated}
                  {(migResult.media_migrated || 0) > 0 ? ` · 图片 ${migResult.media_migrated}` : ""}
                  {(migResult.external_outputs_relocated || 0) > 0
                    ? ` · 外置输出文件 ${migResult.external_outputs_relocated}`
                    : ""}
                </div>
                <div style={{ wordBreak: "break-all" }}>文件: {migResult.target_path}</div>
                {(migResult.target_surface || "both") !== "cli" && (
                  <div
                    style={{
                      marginTop: 6,
                      padding: "6px 8px",
                      borderRadius: 6,
                      background: "rgba(245, 158, 11, 0.12)",
                      border: "1px solid rgba(245, 158, 11, 0.35)",
                      color: "var(--text-primary)",
                      lineHeight: 1.5,
                    }}
                  >
                    💡 <b>桌面端显示提示</b>：
                    {migResult.target_vendor === "antigravity" ? (
                      <>
                        Antigravity 桌面端的侧边栏索引由后台 <code>language_server</code> 进程常驻内存维护，请
                        <b>完全关闭并重启一次 Antigravity 客户端</b>（仅 <code>Ctrl+R</code> 不会重启后台进程），即可在侧边栏对应项目下看到并点开该对话。
                      </>
                    ) : (
                      <>
                        若 {VENDOR_NAMES[migResult.target_vendor]} 桌面客户端当前正处于打开状态，请切回该客户端按{" "}
                        <code>Ctrl+R</code> 重载窗口（或重启一次客户端），即可在侧边栏和会话搜索中立即看到该对话。
                      </>
                    )}
                  </div>
                )}
                {(migResult.target_surface || "both") !== "desktop" && (
                  <>
                    <div style={{ marginTop: 6, fontWeight: 600 }}>点击复制 CLI 续聊命令：</div>
                    <pre
                      style={{
                        margin: "4px 0 0",
                        padding: 8,
                        background: "var(--bg-editor)",
                        borderRadius: 6,
                        cursor: "pointer",
                        whiteSpace: "pre-wrap",
                      }}
                      onClick={() => {
                        navigator.clipboard.writeText(migResult.resume_command);
                        onToast("续聊命令已复制到剪贴板！");
                      }}
                    >
                      {migResult.resume_command}
                    </pre>
                  </>
                )}
              </div>
            )}

            <div style={{ display: "flex", justifyContent: "flex-end", gap: 8 }}>
              <button className="ctrl-btn" onClick={() => setMigOpen(false)}>
                关闭
              </button>
              <button
                className="ctrl-btn ctrl-btn-primary"
                disabled={migBusy}
                onClick={submitMigration}
              >
                {migBusy ? "正在转换写入..." : "执行跨厂商迁移"}
              </button>
            </div>
          </div>
        </div>
      )}
    </>
  );
}
