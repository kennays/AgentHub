import { useEffect, useState } from "react";
import { Plus, Save, Trash2 } from "lucide-react";
import { hubApi } from "../api/client";
import type { MemoryItem } from "../api/types";
import { VendorBadge } from "../components/VendorBadge";

export function MemoriesView({ onToast }: { onToast: (msg: string) => void }) {
  const [vendor, setVendor] = useState<string>("all");
  const [filter, setFilter] = useState<string>("");
  const [items, setItems] = useState<MemoryItem[]>([]);
  const [selected, setSelected] = useState<MemoryItem | null>(null);
  const [draft, setDraft] = useState<string>("");

  const reload = async () => {
    const list = await hubApi.listMemories(vendor);
    setItems(list);
  };

  useEffect(() => {
    reload().catch((e) => onToast(e.message));
  }, [vendor]);

  const filtered = items.filter(
    (m) =>
      !filter ||
      m.title.toLowerCase().includes(filter.toLowerCase()) ||
      m.content.toLowerCase().includes(filter.toLowerCase()) ||
      m.project_path.toLowerCase().includes(filter.toLowerCase()),
  );

  const handleSave = async () => {
    if (!selected) return;
    try {
      const saved = await hubApi.saveMemory(selected.vendor, selected.file_path, draft);
      setSelected(saved);
      onToast("记忆已保存！");
      reload();
    } catch (e: unknown) {
      onToast(`保存失败: ${(e as Error).message}`);
    }
  };

  const handleDelete = async () => {
    if (!selected || !confirm(`确定删除记忆文件 ${selected.title} 吗？`)) return;
    try {
      await hubApi.deleteMemory(selected.vendor, selected.file_path);
      setSelected(null);
      onToast("已删除记忆文件");
      reload();
    } catch (e: unknown) {
      onToast(`删除失败: ${(e as Error).message}`);
    }
  };

  const handleCreate = async () => {
    const fname = prompt("输入新记忆文件名（如 project-conventions.md，默认保存在 Codex memories 下）：", "notes.md");
    if (!fname) return;
    const codexSample = items.find((x) => x.vendor === "codex");
    if (!codexSample) return onToast("未找到本地记忆目录基准路径");
    const dir = codexSample.file_path.replace(/[\\/][^\\/]+$/, "");
    try {
      const created = await hubApi.saveMemory("codex", `${dir}\\${fname}`, `# ${fname}\n\n`);
      await reload();
      setSelected(created);
      setDraft(created.content);
      onToast("已新建记忆文件");
    } catch (e: unknown) {
      onToast((e as Error).message);
    }
  };

  return (
    <>
      <aside className="explorer-pane">
        <div className="explorer-header">
          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
            <strong>本地记忆库 ({filtered.length})</strong>
            <button className="ctrl-btn ctrl-btn-primary" onClick={handleCreate}>
              <Plus size={13} /> 新建
            </button>
          </div>
          <input
            className="ctrl-input"
            placeholder="检索记忆标题或内容..."
            value={filter}
            onChange={(e) => setFilter(e.target.value)}
          />
          <div className="pill-row">
            {["all", "codex", "claude", "antigravity"].map((v) => (
              <button
                key={v}
                className={`pill-btn ${vendor === v ? "active" : ""}`}
                onClick={() => setVendor(v)}
              >
                {v === "all" ? "全部" : v}
              </button>
            ))}
          </div>
        </div>
        <div className="explorer-list">
          {filtered.map((m) => (
            <div
              key={m.id}
              className={`session-item ${selected?.file_path === m.file_path ? "active" : ""}`}
              onClick={() => {
                setSelected(m);
                setDraft(m.content);
              }}
            >
              <div style={{ display: "flex", justifyContent: "space-between" }}>
                <VendorBadge vendor={m.vendor} />
                <span className="vbadge vbadge-neutral">{m.scope}</span>
              </div>
              <div className="session-item-title">{m.title}</div>
              <div className="session-item-meta">
                <span>{m.project_path || "全局"}</span>
                <span>{(m.size_bytes / 1024).toFixed(1)} KB</span>
              </div>
            </div>
          ))}
        </div>
      </aside>

      <main className="editor-pane">
        {!selected ? (
          <div style={{ margin: "auto", color: "var(--text-tertiary)" }}>
            在左侧选择任意本地记忆文件进行查看或在线修改
          </div>
        ) : (
          <>
            <header className="editor-header">
              <div>
                <div style={{ display: "flex", gap: 8, alignItems: "center", marginBottom: 4 }}>
                  <VendorBadge vendor={selected.vendor} />
                  <strong>{selected.title}</strong>
                </div>
                <div style={{ fontSize: 11.5, color: "var(--text-tertiary)" }}>{selected.file_path}</div>
              </div>
              <div style={{ display: "flex", gap: 8 }}>
                <button className="ctrl-btn ctrl-btn-danger" onClick={handleDelete}>
                  <Trash2 size={13} /> 删除
                </button>
                <button className="ctrl-btn ctrl-btn-primary" onClick={handleSave}>
                  <Save size={13} /> 保存记忆
                </button>
              </div>
            </header>
            <div style={{ flex: 1, padding: 16, display: "flex" }}>
              <textarea
                className="ctrl-textarea"
                style={{ flex: 1, width: "100%", resize: "none" }}
                value={draft}
                onChange={(e) => setDraft(e.target.value)}
              />
            </div>
          </>
        )}
      </main>
    </>
  );
}
