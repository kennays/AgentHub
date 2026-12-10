import { useEffect, useState } from "react";
import { Radio, Save } from "lucide-react";
import { hubApi } from "../api/client";
import type { Vendor, VendorPreferences } from "../api/types";
import { VENDOR_NAMES, VendorBadge } from "../components/VendorBadge";

export function PreferencesView({ onToast }: { onToast: (msg: string) => void }) {
  const [prefs, setPrefs] = useState<Record<Vendor, VendorPreferences> | null>(null);
  const [globalInstr, setGlobalInstr] = useState<string>("");
  const [targets, setTargets] = useState<Vendor[]>(["codex", "claude", "antigravity"]);

  const reload = async () => {
    const data = await hubApi.getPreferences();
    setPrefs(data);
    setGlobalInstr(
      data.codex?.instructions_content ||
        data.claude?.instructions_content ||
        data.antigravity?.instructions_content ||
        "",
    );
  };

  useEffect(() => {
    reload().catch((e) => onToast(e.message));
  }, []);

  if (!prefs) {
    return (
      <main className="editor-pane">
        <div style={{ margin: "auto", color: "var(--text-tertiary)" }}>正在读取各平台配置...</div>
      </main>
    );
  }

  return (
    <main className="editor-pane">
      <header className="editor-header">
        <strong>⚙️ 个人偏好与全局指令集中管理</strong>
      </header>
      <div className="editor-scroll">
        <div className="hub-card" style={{ marginBottom: 18 }}>
          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
            <div>
              <strong style={{ fontSize: 14 }}>🌐 全局个人偏好指令（一处修改，三家广播同步）</strong>
              <div style={{ fontSize: 12, color: "var(--text-tertiary)" }}>
                同步至 Codex (`AGENTS.md`)、Claude Code (`CLAUDE.md`)、Antigravity (`GEMINI.md`，超 22KB 自动分片)
              </div>
            </div>
            <button
              className="ctrl-btn ctrl-btn-primary"
              onClick={async () => {
                if (targets.length === 0) return onToast("请至少勾选一个平台");
                await hubApi.broadcastInstructions(globalInstr, targets);
                onToast(`全局指令已同步至: ${targets.map((t) => VENDOR_NAMES[t]).join(", ")}`);
                reload();
              }}
            >
              <Radio size={13} /> 一键广播同步
            </button>
          </div>
          <div style={{ display: "flex", gap: 16, fontSize: 12.5 }}>
            {(["codex", "claude", "antigravity"] as Vendor[]).map((v) => (
              <label key={v} style={{ cursor: "pointer" }}>
                <input
                  type="checkbox"
                  checked={targets.includes(v)}
                  onChange={() =>
                    setTargets((cur) => (cur.includes(v) ? cur.filter((x) => x !== v) : [...cur, v]))
                  }
                />{" "}
                {VENDOR_NAMES[v]}
              </label>
            ))}
          </div>
          <textarea
            className="ctrl-textarea"
            rows={6}
            value={globalInstr}
            onChange={(e) => setGlobalInstr(e.target.value)}
            placeholder="例如：默认使用中文简洁回复；Python 环境一律优先使用本机 Conda..."
          />
        </div>

        <div className="card-grid">
          {(["codex", "claude", "antigravity"] as Vendor[]).map((v) => {
            const p = prefs[v];
            return (
              <VendorPrefCard
                key={v}
                pref={p}
                onSaved={() => {
                  onToast(`${VENDOR_NAMES[v]} 配置已保存！`);
                  reload();
                }}
              />
            );
          })}
        </div>
      </div>
    </main>
  );
}

function VendorPrefCard({
  pref,
  onSaved,
}: {
  pref: VendorPreferences;
  onSaved: () => void;
}) {
  const [model, setModel] = useState(pref.model || "");
  const [effort, setEffort] = useState(pref.reasoning_effort || "");
  const [sandbox, setSandbox] = useState(pref.sandbox_mode || "");
  const [approval, setApproval] = useState(pref.approval_policy || "");

  return (
    <div className="hub-card">
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
        <VendorBadge vendor={pref.vendor} />
        <button
          className="ctrl-btn ctrl-btn-primary"
          onClick={async () => {
            await hubApi.updateVendorPreferences(pref.vendor, {
              model,
              reasoning_effort: effort,
              sandbox_mode: sandbox,
              approval_policy: approval,
            });
            onSaved();
          }}
        >
          <Save size={12} /> 保存
        </button>
      </div>
      <div style={{ fontSize: 11, color: "var(--text-tertiary)", wordBreak: "break-all" }}>
        {pref.config_path}
      </div>

      <label style={{ fontSize: 11.5, color: "var(--text-secondary)" }}>默认模型</label>
      <input className="ctrl-input" value={model} onChange={(e) => setModel(e.target.value)} />

      <label style={{ fontSize: 11.5, color: "var(--text-secondary)" }}>推理强度 (Effort)</label>
      <input className="ctrl-input" value={effort} onChange={(e) => setEffort(e.target.value)} />

      <label style={{ fontSize: 11.5, color: "var(--text-secondary)" }}>沙箱模式 (Sandbox)</label>
      <input className="ctrl-input" value={sandbox} onChange={(e) => setSandbox(e.target.value)} />

      <label style={{ fontSize: 11.5, color: "var(--text-secondary)" }}>执行审批策略</label>
      <input className="ctrl-input" value={approval} onChange={(e) => setApproval(e.target.value)} />
    </div>
  );
}
