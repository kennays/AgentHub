import { useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, BookOpen, Code2, Eye, Lock, RefreshCw, Save, Trash2 } from "lucide-react";
import { useEffect, useState } from "react";
import { hubApi } from "../../api/client";
import { queryKeys, useMemoriesQuery } from "../../api/queries";
import type { MemoryItem } from "../../api/types";
import { MarkdownRenderer } from "../../components/MarkdownRenderer";
import {
  Badge,
  Button,
  EmptyState,
  SegmentedControl,
  useConfirm,
  useToast,
  VendorBadge,
} from "../../components/ui";
import { useI18n } from "../../i18n/I18nProvider";
import { CreateMemoryModal } from "./CreateMemoryModal";
import { MemorySidebar } from "./MemorySidebar";

export function MemoriesView() {
  const { t, fmt } = useI18n();
  const toast = useToast();
  const confirm = useConfirm();
  const qc = useQueryClient();

  const [vendor, setVendor] = useState<string>("all");
  const [filter, setFilter] = useState<string>("");
  const [selected, setSelected] = useState<MemoryItem | null>(null);
  const [draft, setDraft] = useState<string>("");
  const [editorMode, setEditorMode] = useState<"edit" | "preview">("edit");
  const [saving, setSaving] = useState<boolean>(false);
  const [createOpen, setCreateOpen] = useState<boolean>(false);
  const [externalDiskItem, setExternalDiskItem] = useState<MemoryItem | null>(null);

  const memoriesQuery = useMemoriesQuery(vendor);
  const items = memoriesQuery.data || [];
  const isDirty = Boolean(selected && draft !== selected.content);

  useEffect(() => {
    if (memoriesQuery.error) {
      toast.error((memoriesQuery.error as Error).message);
    }
  }, [memoriesQuery.error, toast]);

  // Reconcile open editor buffer when background SSE invalidation refreshes `items`
  useEffect(() => {
    if (!selected || !memoriesQuery.data) return;
    const fresh = memoriesQuery.data.find((m) => m.file_path === selected.file_path);
    if (!fresh) {
      if (!isDirty) {
        setSelected(null);
        setDraft("");
        setExternalDiskItem(null);
      }
      return;
    }
    if (fresh.content !== selected.content) {
      if (!isDirty || fresh.content === draft) {
        setSelected(fresh);
        setDraft(fresh.content);
        setExternalDiskItem(null);
      } else {
        setExternalDiskItem(fresh);
      }
    }
  }, [memoriesQuery.data, selected, isDirty, draft]);

  const filtered = items.filter(
    (m) =>
      !filter ||
      m.title.toLowerCase().includes(filter.toLowerCase()) ||
      m.content.toLowerCase().includes(filter.toLowerCase()) ||
      m.project_path.toLowerCase().includes(filter.toLowerCase()),
  );

  const invalidateMemories = () => {
    void qc.invalidateQueries({ queryKey: queryKeys.memoriesRoot });
    void qc.invalidateQueries({ queryKey: queryKeys.overview });
  };

  const handleSave = async () => {
    if (!selected || !selected.writable) return;
    setSaving(true);
    try {
      const saved = await hubApi.saveMemory(selected.vendor, selected.file_path, draft);
      setSelected(saved);
      setDraft(saved.content);
      setExternalDiskItem(null);
      toast.success(t.memories.savedToast);
      invalidateMemories();
    } catch (e: unknown) {
      toast.error(fmt(t.memories.saveFailedToast, { error: (e as Error).message }));
    } finally {
      setSaving(false);
    }
  };

  const handleDelete = async () => {
    if (!selected || !selected.writable) return;
    const ok = await confirm({
      title: t.memories.deleteConfirmTitle,
      description: fmt(t.memories.deleteConfirmDesc, { title: selected.title }),
      danger: true,
    });
    if (!ok) return;

    try {
      await hubApi.deleteMemory(selected.vendor, selected.file_path);
      setSelected(null);
      setDraft("");
      toast.success(t.memories.deletedToast);
      invalidateMemories();
    } catch (e: unknown) {
      toast.error(fmt(t.memories.deleteFailedToast, { error: (e as Error).message }));
    }
  };

  return (
    <>
      <MemorySidebar
        vendor={vendor}
        onVendorChange={setVendor}
        filter={filter}
        onFilterChange={setFilter}
        items={filtered}
        selectedPath={selected?.file_path || null}
        onSelect={(m) => {
          setSelected(m);
          setDraft(m.content);
          setExternalDiskItem(null);
          if (!m.writable) setEditorMode("preview");
        }}
        onOpenCreate={() => setCreateOpen(true)}
      />

      <main className="ah-canvas">
        {!selected ? (
          <EmptyState
            icon={<BookOpen size={20} />}
            title={t.memories.emptySelectTitle}
            description={t.memories.emptySelectDesc}
          />
        ) : (
          <>
            <header className="ah-canvas-header">
              <div className="ah-canvas-header-main">
                <div className="ah-canvas-title-row">
                  <VendorBadge vendor={selected.vendor} />
                  <span className="ah-canvas-title">{selected.title}</span>
                  {!selected.writable && (
                    <Badge tone="warning">
                      <Lock size={10.5} />
                      <span>{t.common.readOnly}</span>
                    </Badge>
                  )}
                  {isDirty && <Badge tone="accent">{t.common.unsaved}</Badge>}
                </div>
                <div className="ah-canvas-subtitle">
                  <code style={{ fontSize: 11 }}>{selected.file_path}</code>
                </div>
              </div>

              <div className="ah-canvas-actions">
                <SegmentedControl<"edit" | "preview">
                  value={editorMode}
                  onChange={setEditorMode}
                  options={[
                    { value: "edit", label: t.memories.modeEdit, icon: <Code2 size={12} /> },
                    { value: "preview", label: t.memories.modePreview, icon: <Eye size={12} /> },
                  ]}
                />

                {selected.writable && (
                  <>
                    <Button variant="danger" icon={<Trash2 size={13} />} onClick={handleDelete}>
                      {t.common.delete}
                    </Button>
                    <Button
                      variant="primary"
                      icon={<Save size={13} />}
                      loading={saving}
                      disabled={!isDirty}
                      onClick={handleSave}
                    >
                      {t.memories.saveBtn}
                    </Button>
                  </>
                )}
              </div>
            </header>

            {!selected.writable && (
              <div style={{ padding: "12px 20px 0" }}>
                <div className="ui-callout ui-callout-warning">
                  <Lock size={14} color="var(--warning-text)" style={{ flexShrink: 0, marginTop: 2 }} />
                  <span>{t.memories.readOnlyBanner}</span>
                </div>
              </div>
            )}

            {externalDiskItem && (
              <div style={{ padding: "12px 20px 0" }}>
                <div
                  className="ui-callout ui-callout-warning"
                  style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 12 }}
                >
                  <span style={{ display: "inline-flex", alignItems: "center", gap: 8 }}>
                    <AlertTriangle size={14} color="var(--warning-text)" style={{ flexShrink: 0 }} />
                    <span>{t.common.externalDiskUpdated}</span>
                  </span>
                  <span style={{ display: "inline-flex", gap: 8, flexShrink: 0 }}>
                    <Button
                      size="sm"
                      icon={<RefreshCw size={12} />}
                      onClick={() => {
                        setSelected(externalDiskItem);
                        setDraft(externalDiskItem.content);
                        setExternalDiskItem(null);
                      }}
                    >
                      {t.common.reloadFromDisk}
                    </Button>
                    <Button size="sm" variant="secondary" onClick={() => setExternalDiskItem(null)}>
                      {t.common.keepCurrentEdit}
                    </Button>
                  </span>
                </div>
              </div>
            )}

            {editorMode === "edit" ? (
              <div style={{ flex: 1, padding: "16px 20px 20px", display: "flex", minHeight: 0 }}>
                <textarea
                  className="ui-textarea"
                  style={{ flex: 1, height: "100%", resize: "none" }}
                  value={draft}
                  readOnly={!selected.writable}
                  onChange={(e) => setDraft(e.target.value)}
                />
              </div>
            ) : (
              <div className="ah-canvas-scroll">
                <div className="ui-card" style={{ maxWidth: 920, margin: "0 auto" }}>
                  <MarkdownRenderer content={draft} />
                </div>
              </div>
            )}
          </>
        )}
      </main>

      <CreateMemoryModal
        open={createOpen}
        items={items}
        onClose={() => setCreateOpen(false)}
        onCreated={(created) => {
          invalidateMemories();
          setSelected(created);
          setDraft(created.content);
          setEditorMode("edit");
        }}
      />
    </>
  );
}
