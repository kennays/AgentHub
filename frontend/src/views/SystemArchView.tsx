import { useEffect, useState } from "react";
import { Cloud, Plus, ShieldCheck } from "lucide-react";
import { hubApi } from "../api/client";
import type { MigrationResult, SchemaDriftNotice, SystemStatus } from "../api/types";
import { formatShortTime, VendorBadge } from "../components/VendorBadge";

export function SystemArchView({ onToast }: { onToast: (msg: string) => void }) {
  const [status, setStatus] = useState<SystemStatus | null>(null);
  const [drifts, setDrifts] = useState<SchemaDriftNotice[]>([]);
  const [migrations, setMigrations] = useState<MigrationResult[]>([]);
  const [mappings, setMappings] = useState<Array<{ label: string; remote_prefix: string; local_prefix: string }>>([]);

  const reload = async () => {
    const [st, dh, migs] = await Promise.all([
      hubApi.getSystemStatus(),
      hubApi.getSchemaHealth(),
      hubApi.listMigrations(),
    ]);
    setStatus(st);
    setDrifts(dh.notices);
    setMigrations(migs);
    setMappings(st.path_mappings || []);
  };

  useEffect(() => {
    reload().catch((e) => onToast(e.message));
  }, []);

  return (
    <main className="editor-pane">
      <header className="editor-header">
        <strong>🛡️ 厂商版本兼容监控 · 多机/云协同预留 · 迁移历史</strong>
      </header>

      <div className="editor-scroll" style={{ display: "flex", flexDirection: "column", gap: 18 }}>
        {/* 1. Vendor Schema Evolution & Drift Telemetry */}
        <div className="hub-card">
          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
            <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
              <ShieldCheck size={17} color="var(--success)" />
              <strong>厂商版本升级容错与新增字段漂移监控 (Forward-Compat Monitor)</strong>
            </div>
            <span className="vbadge vbadge-neutral">
              观测到新增/未映射特征: {drifts.length} 项（均已无损透传保留）
            </span>
          </div>
          <div style={{ fontSize: 12, color: "var(--text-secondary)" }}>
            当 Codex / Claude Code / Antigravity 升级引入新字段、新消息块或新 SQLite 列时，底层解析器自动透传至{" "}
            <code>extra_fields</code> / <code>EventKind.EXTENSION</code> 并在此告警，绝不崩溃或静默丢数据。新工具可直接编辑{" "}
            <code>backend/app/vendors/tool_spec/tool_mappings.json</code> 热加载生效。
          </div>
          {drifts.length > 0 && (
            <div style={{ maxHeight: 220, overflowY: "auto", border: "1px solid var(--border)", borderRadius: 6 }}>
              <table style={{ width: "100%", borderCollapse: "collapse", fontSize: 12 }}>
                <thead>
                  <tr style={{ background: "var(--bg-sidebar)", textAlign: "left" }}>
                    <th style={{ padding: "6px 10px" }}>厂商</th>
                    <th style={{ padding: "6px 10px" }}>模块</th>
                    <th style={{ padding: "6px 10px" }}>类型</th>
                    <th style={{ padding: "6px 10px" }}>新增标识 / 字段</th>
                    <th style={{ padding: "6px 10px" }}>次数</th>
                  </tr>
                </thead>
                <tbody>
                  {drifts.map((d, i) => (
                    <tr key={i} style={{ borderTop: "1px solid var(--border-subtle)" }}>
                      <td style={{ padding: "5px 10px" }}>
                        <VendorBadge vendor={d.vendor} />
                      </td>
                      <td style={{ padding: "5px 10px" }}>
                        <code>{d.component}</code>
                      </td>
                      <td style={{ padding: "5px 10px" }}>{d.kind}</td>
                      <td style={{ padding: "5px 10px" }}>
                        <code>{d.identifier}</code>
                        {d.sample_keys.length > 0 && (
                          <span style={{ color: "var(--text-tertiary)", marginLeft: 6 }}>
                            ({d.sample_keys.join(", ")})
                          </span>
                        )}
                      </td>
                      <td style={{ padding: "5px 10px" }}>{d.count}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>

        {/* 2. Runtime, Multi-OS (Win/Mac), Paid Cloud & Remote Command Bus Seams */}
        {status && (
          <div className="card-grid">
            <div className="hub-card">
              <strong>💻 当前运行环境 & 跨平台抽象层 (OSPlatformAdapter)</strong>
              <div style={{ fontSize: 12, color: "var(--text-secondary)", lineHeight: 1.7 }}>
                <div>操作系统适配: <code>{status.os}</code> (已预置 Windows & macOS 双适配层)</div>
                <div>Conda Python: <code>{status.python_executable}</code> ({status.python_version})</div>
                <div>本机设备 ID: <code>{status.device_id}</code></div>
              </div>
            </div>

            <div className="hub-card">
              <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
                <Cloud size={15} />
                <strong>云协同 / 付费订阅权限 / 远端指令总线接口</strong>
              </div>
              <div style={{ fontSize: 12, color: "var(--text-secondary)", lineHeight: 1.7 }}>
                <div>当前订阅层级: <span className="vbadge vbadge-neutral">{status.account.tier}</span> (本地功能全开)</div>
                <div>多机云同步通道: {status.cloud_sync_connected ? "已连接" : "未接入云端 (SQLite 已预留 revision/hash/tombstone)"}</div>
                <div>远程移动端指令总线: <code>POST /api/command</code> 已就绪（默认受权限门控保护）</div>
              </div>
            </div>
          </div>
        )}

        {/* 3. Multi-Machine Workspace Path Mapping (Win PC <-> Laptop <-> Mac) */}
        <div className="hub-card">
          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
            <strong>🔀 多机工作区路径映射表（公司电脑 ↔ 笔记本 ↔ Mac 迁移自动转换 cwd）</strong>
            <div style={{ display: "flex", gap: 8 }}>
              <button
                className="ctrl-btn"
                onClick={() =>
                  setMappings((cur) => [...cur, { label: "双机映射", remote_prefix: "", local_prefix: "" }])
                }
              >
                <Plus size={12} /> 添加规则
              </button>
              <button
                className="ctrl-btn ctrl-btn-primary"
                onClick={async () => {
                  await hubApi.savePathMappings(mappings);
                  onToast("多机路径映射规则已保存！");
                  reload();
                }}
              >
                保存规则
              </button>
            </div>
          </div>
          {mappings.length === 0 ? (
            <div style={{ fontSize: 12, color: "var(--text-tertiary)" }}>
              暂无映射规则（例如可将另一台电脑的 <code>C:/Work/UnitopAgent</code> 自动映射为本机的 <code>D:/UnitopAgent</code>）
            </div>
          ) : (
            mappings.map((m, idx) => (
              <div key={idx} style={{ display: "flex", gap: 8 }}>
                <input
                  className="ctrl-input"
                  style={{ flex: 1 }}
                  placeholder="源机器路径前缀 (如 C:/Users/other/proj)"
                  value={m.remote_prefix}
                  onChange={(e) =>
                    setMappings((cur) =>
                      cur.map((item, i) => (i === idx ? { ...item, remote_prefix: e.target.value } : item)),
                    )
                  }
                />
                <span style={{ alignSelf: "center" }}>➔</span>
                <input
                  className="ctrl-input"
                  style={{ flex: 1 }}
                  placeholder="本机路径前缀 (如 D:/proj)"
                  value={m.local_prefix}
                  onChange={(e) =>
                    setMappings((cur) =>
                      cur.map((item, i) => (i === idx ? { ...item, local_prefix: e.target.value } : item)),
                    )
                  }
                />
              </div>
            ))
          )}
        </div>

        {/* 4. Cross-Vendor Migration History */}
        <div className="hub-card">
          <strong>📜 跨厂商迁移历史记录 ({migrations.length})</strong>
          {migrations.length === 0 ? (
            <div style={{ fontSize: 12, color: "var(--text-tertiary)" }}>暂无迁移记录</div>
          ) : (
            migrations.map((m, i) => (
              <div
                key={i}
                style={{
                  borderTop: "1px solid var(--border-subtle)",
                  paddingTop: 10,
                  display: "flex",
                  flexDirection: "column",
                  gap: 4,
                }}
              >
                <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                  <div style={{ display: "flex", gap: 6, alignItems: "center" }}>
                    <VendorBadge vendor={m.source_vendor} /> <span>➔</span>{" "}
                    <VendorBadge vendor={m.target_vendor} />
                    <span style={{ fontSize: 12, color: "var(--text-secondary)" }}>
                      事件 {m.events_migrated} · 思考 {m.thinking_blocks_migrated} · 工具转换 {m.tool_calls_translated}
                    </span>
                  </div>
                  <span style={{ fontSize: 11.5, color: "var(--text-tertiary)" }}>
                    {formatShortTime(m.created_at)}
                  </span>
                </div>
                <code
                  style={{
                    background: "var(--code-bg)",
                    padding: "6px 10px",
                    borderRadius: 6,
                    fontSize: 12,
                    cursor: "pointer",
                  }}
                  onClick={() => {
                    navigator.clipboard.writeText(m.resume_command);
                    onToast("已复制续聊命令");
                  }}
                >
                  {m.resume_command}
                </code>
              </div>
            ))
          )}
        </div>
      </div>
    </main>
  );
}
