import { useEffect, useState } from "react";
import { Plus, Share2, Trash2 } from "lucide-react";
import { hubApi } from "../api/client";
import type { McpServerItem, PluginItem, SkillItem, Vendor } from "../api/types";
import { VENDOR_NAMES, VendorBadge } from "../components/VendorBadge";

export function ExtensionsView({ onToast }: { onToast: (msg: string) => void }) {
  const [sub, setSub] = useState<"skills" | "plugins" | "mcp">("skills");
  const [skills, setSkills] = useState<SkillItem[]>([]);
  const [plugins, setPlugins] = useState<PluginItem[]>([]);
  const [mcps, setMcps] = useState<McpServerItem[]>([]);

  // Skill modal
  const [skOpen, setSkOpen] = useState(false);
  const [skName, setSkName] = useState("");
  const [skContent, setSkContent] = useState("");
  const [skTargets, setSkTargets] = useState<Vendor[]>(["codex", "claude", "antigravity"]);

  // MCP modal
  const [mcpOpen, setMcpOpen] = useState(false);
  const [mcpName, setMcpName] = useState("");
  const [mcpTransport, setMcpTransport] = useState<"stdio" | "http">("stdio");
  const [mcpCmd, setMcpCmd] = useState("");
  const [mcpUrl, setMcpUrl] = useState("");
  const [mcpTargets, setMcpTargets] = useState<Vendor[]>(["codex", "claude", "antigravity"]);

  const reload = async () => {
    if (sub === "skills") setSkills(await hubApi.listSkills());
    else if (sub === "plugins") setPlugins(await hubApi.listPlugins());
    else setMcps(await hubApi.listMcpServers());
  };

  useEffect(() => {
    reload().catch((e) => onToast(e.message));
  }, [sub]);

  const toggleVendorInList = (list: Vendor[], v: Vendor): Vendor[] =>
    list.includes(v) ? list.filter((x) => x !== v) : [...list, v];

  const handleSaveSkill = async () => {
    if (!skName.trim() || skTargets.length === 0) return onToast("请填写 Skill 名称并勾选目标平台");
    try {
      await hubApi.distributeSkill(skName.trim(), skContent, skTargets);
      setSkOpen(false);
      onToast("Skill 已保存并分发至所选平台！");
      reload();
    } catch (e: unknown) {
      onToast((e as Error).message);
    }
  };

  const handleSaveMcp = async () => {
    if (!mcpName.trim() || mcpTargets.length === 0) return onToast("请填写 MCP 名称并勾选目标平台");
    const cfg: Record<string, unknown> = { transport: mcpTransport };
    if (mcpTransport === "http") {
      cfg.url = mcpUrl.trim();
    } else {
      const parts = mcpCmd.trim().split(/\s+/).filter(Boolean);
      cfg.command = parts[0] || "";
      cfg.args = parts.slice(1);
    }
    try {
      await hubApi.distributeMcpServer(mcpName.trim(), cfg, mcpTargets);
      setMcpOpen(false);
      onToast("MCP Server 已同步至所选平台！");
      reload();
    } catch (e: unknown) {
      onToast((e as Error).message);
    }
  };

  return (
    <main className="editor-pane">
      <header className="editor-header">
        <div className="pill-row">
          <button
            className={`pill-btn ${sub === "skills" ? "active" : ""}`}
            onClick={() => setSub("skills")}
          >
            ⚡ Skills ({skills.length || "..."})
          </button>
          <button
            className={`pill-btn ${sub === "plugins" ? "active" : ""}`}
            onClick={() => setSub("plugins")}
          >
            🔌 Plugins ({plugins.length || "..."})
          </button>
          <button
            className={`pill-btn ${sub === "mcp" ? "active" : ""}`}
            onClick={() => setSub("mcp")}
          >
            🛠️ MCP Servers ({mcps.length || "..."})
          </button>
        </div>
        <div>
          {sub === "skills" && (
            <button
              className="ctrl-btn ctrl-btn-primary"
              onClick={() => {
                setSkName("");
                setSkContent("---\nname: custom-workflow\ndescription: 触发场景说明\n---\n\n步骤...\n");
                setSkOpen(true);
              }}
            >
              <Plus size={13} /> 新建 / 跨家分发 Skill
            </button>
          )}
          {sub === "mcp" && (
            <button className="ctrl-btn ctrl-btn-primary" onClick={() => setMcpOpen(true)}>
              <Plus size={13} /> 新增 / 跨家同步 MCP
            </button>
          )}
        </div>
      </header>

      <div className="editor-scroll">
        {sub === "skills" && (
          <div className="card-grid">
            {skills.map((sk) => (
              <div key={sk.id} className="hub-card">
                <div style={{ display: "flex", justifyContent: "space-between" }}>
                  <VendorBadge vendor={sk.vendor} />
                  <span className="vbadge vbadge-neutral">{sk.scope}</span>
                </div>
                <strong style={{ fontSize: 14 }}>⚡ {sk.name}</strong>
                <div style={{ fontSize: 12, color: "var(--text-secondary)", flex: 1 }}>
                  {sk.description || "无描述"}
                </div>
                <div style={{ fontSize: 11, color: "var(--text-tertiary)", wordBreak: "break-all" }}>
                  {sk.skill_md_path}
                </div>
                <div style={{ display: "flex", gap: 8, marginTop: 4 }}>
                  <button
                    className="ctrl-btn"
                    onClick={() => {
                      setSkName(sk.name);
                      setSkContent(sk.content);
                      setSkOpen(true);
                    }}
                  >
                    <Share2 size={12} /> 编辑 / 分发
                  </button>
                  {sk.writable && (
                    <button
                      className="ctrl-btn ctrl-btn-danger"
                      onClick={async () => {
                        if (!confirm(`确定删除 ${sk.name} 吗？`)) return;
                        await hubApi.deleteSkill(sk.vendor, sk.skill_md_path);
                        onToast("已删除 Skill");
                        reload();
                      }}
                    >
                      <Trash2 size={12} />
                    </button>
                  )}
                </div>
              </div>
            ))}
          </div>
        )}

        {sub === "plugins" && (
          <div className="card-grid">
            {plugins.map((p) => (
              <div key={p.id} className="hub-card">
                <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                  <VendorBadge vendor={p.vendor} />
                  <label style={{ fontSize: 12, cursor: "pointer" }}>
                    <input
                      type="checkbox"
                      checked={p.enabled}
                      onChange={async (e) => {
                        await hubApi.togglePlugin(p.vendor, p.name, e.target.checked);
                        onToast(`${p.display_name || p.name} 已${e.target.checked ? "启用" : "禁用"}`);
                        reload();
                      }}
                    />{" "}
                    {p.enabled ? "已启用" : "已禁用"}
                  </label>
                </div>
                <strong style={{ fontSize: 14 }}>🔌 {p.display_name || p.name}</strong>
                <div style={{ fontSize: 12, color: "var(--text-secondary)", flex: 1 }}>
                  {p.description}
                </div>
                {p.capabilities.length > 0 && (
                  <div style={{ fontSize: 11, color: "var(--accent)" }}>
                    能力: {p.capabilities.join(" · ")}
                  </div>
                )}
              </div>
            ))}
          </div>
        )}

        {sub === "mcp" && (
          <div className="card-grid">
            {mcps.map((m) => (
              <div key={m.id} className="hub-card">
                <div style={{ display: "flex", justifyContent: "space-between" }}>
                  <VendorBadge vendor={m.vendor} />
                  <span className="vbadge vbadge-neutral">
                    {m.transport} · {m.scope}
                  </span>
                </div>
                <strong style={{ fontSize: 14 }}>🛠️ {m.name}</strong>
                <div
                  style={{
                    fontFamily: "var(--font-mono)",
                    fontSize: 11.5,
                    color: "var(--text-secondary)",
                    wordBreak: "break-all",
                    flex: 1,
                  }}
                >
                  {m.url ? `URL: ${m.url}` : `CMD: ${m.command || ""} ${(m.args || []).join(" ")}`}
                </div>
                {m.env_keys.length > 0 && (
                  <div style={{ fontSize: 11, color: "var(--warning-amber)" }}>
                    环境变量(已脱敏): {m.env_keys.join(", ")}
                  </div>
                )}
                {m.scope === "global" && (
                  <button
                    className="ctrl-btn ctrl-btn-danger"
                    style={{ alignSelf: "flex-start" }}
                    onClick={async () => {
                      if (!confirm(`确定移除 ${m.name} 吗？`)) return;
                      await hubApi.deleteMcpServer(m.vendor, m.name);
                      onToast("已移除 MCP");
                      reload();
                    }}
                  >
                    <Trash2 size={12} /> 移除
                  </button>
                )}
              </div>
            ))}
          </div>
        )}
      </div>

      {skOpen && (
        <div className="modal-overlay" onClick={() => setSkOpen(false)}>
          <div className="modal-box" onClick={(e) => e.stopPropagation()}>
            <strong>⚡ 编辑并跨平台分发 Skill</strong>
            <input
              className="ctrl-input"
              placeholder="Skill 目录名称 (kebab-case)"
              value={skName}
              onChange={(e) => setSkName(e.target.value)}
            />
            <div style={{ display: "flex", gap: 14, fontSize: 12.5 }}>
              {(["codex", "claude", "antigravity"] as Vendor[]).map((v) => (
                <label key={v} style={{ cursor: "pointer" }}>
                  <input
                    type="checkbox"
                    checked={skTargets.includes(v)}
                    onChange={() => setSkTargets((cur) => toggleVendorInList(cur, v))}
                  />{" "}
                  {VENDOR_NAMES[v]}
                </label>
              ))}
            </div>
            <textarea
              className="ctrl-textarea"
              rows={12}
              value={skContent}
              onChange={(e) => setSkContent(e.target.value)}
            />
            <div style={{ display: "flex", justifyContent: "flex-end", gap: 8 }}>
              <button className="ctrl-btn" onClick={() => setSkOpen(false)}>
                取消
              </button>
              <button className="ctrl-btn ctrl-btn-primary" onClick={handleSaveSkill}>
                保存并分发
              </button>
            </div>
          </div>
        </div>
      )}

      {mcpOpen && (
        <div className="modal-overlay" onClick={() => setMcpOpen(false)}>
          <div className="modal-box" onClick={(e) => e.stopPropagation()}>
            <strong>🛠️ 新增并跨平台分发 MCP Server</strong>
            <input
              className="ctrl-input"
              placeholder="MCP 名称 (如 context7)"
              value={mcpName}
              onChange={(e) => setMcpName(e.target.value)}
            />
            <select
              className="ctrl-select"
              value={mcpTransport}
              onChange={(e) => setMcpTransport(e.target.value as "stdio" | "http")}
            >
              <option value="stdio">stdio (本地命令)</option>
              <option value="http">HTTP / Streamable HTTP URL</option>
            </select>
            {mcpTransport === "stdio" ? (
              <input
                className="ctrl-input"
                placeholder="例如: npx -y @upstash/context7-mcp"
                value={mcpCmd}
                onChange={(e) => setMcpCmd(e.target.value)}
              />
            ) : (
              <input
                className="ctrl-input"
                placeholder="https://..."
                value={mcpUrl}
                onChange={(e) => setMcpUrl(e.target.value)}
              />
            )}
            <div style={{ display: "flex", gap: 14, fontSize: 12.5 }}>
              {(["codex", "claude", "antigravity"] as Vendor[]).map((v) => (
                <label key={v} style={{ cursor: "pointer" }}>
                  <input
                    type="checkbox"
                    checked={mcpTargets.includes(v)}
                    onChange={() => setMcpTargets((cur) => toggleVendorInList(cur, v))}
                  />{" "}
                  {VENDOR_NAMES[v]}
                </label>
              ))}
            </div>
            <div style={{ display: "flex", justifyContent: "flex-end", gap: 8 }}>
              <button className="ctrl-btn" onClick={() => setMcpOpen(false)}>
                取消
              </button>
              <button className="ctrl-btn ctrl-btn-primary" onClick={handleSaveMcp}>
                保存并同步
              </button>
            </div>
          </div>
        </div>
      )}
    </main>
  );
}
