import { useEffect, useState } from "react";
import { FilePlus2 } from "lucide-react";
import { hubApi } from "../../api/client";
import { useSystemStatusQuery } from "../../api/queries";
import type { MemoryItem, Vendor } from "../../api/types";
import { Button, Modal, useToast } from "../../components/ui";
import { useI18n } from "../../i18n/I18nProvider";
import { getVendorMeta, useVendorIds } from "../../theme/vendors";

function inferDirectoryForVendor(
  vendor: Vendor,
  items: MemoryItem[],
  detectedPaths: Record<string, string>,
): string {
  const writableSample = items.find((x) => x.vendor === vendor && x.writable);
  const anySample = writableSample || items.find((x) => x.vendor === vendor);
  if (anySample) {
    return anySample.file_path.replace(/[\\/][^\\/]+$/, "");
  }
  const root =
    detectedPaths[`${vendor}_home`] ||
    (vendor === "antigravity" ? detectedPaths.gemini_home : "") ||
    detectedPaths[vendor] ||
    "";
  if (!root) return "";
  if (vendor === "codex") return `${root}\\memories`;
  return root;
}

export function CreateMemoryModal({
  open,
  items,
  onClose,
  onCreated,
}: {
  open: boolean;
  items: MemoryItem[];
  onClose: () => void;
  onCreated: (created: MemoryItem) => void;
}) {
  const { t } = useI18n();
  const toast = useToast();
  const vendorIds = useVendorIds();
  const statusQuery = useSystemStatusQuery();

  const [vendor, setVendor] = useState<Vendor>(() => vendorIds[0] || "codex");
  const [dir, setDir] = useState<string>("");
  const [fileName, setFileName] = useState<string>("notes.md");
  const [busy, setBusy] = useState<boolean>(false);

  useEffect(() => {
    if (!open) return;
    const paths = statusQuery.data?.detected_paths || {};
    setDir(inferDirectoryForVendor(vendor, items, paths));
  }, [vendor, open, items, statusQuery.data]);

  const handleSubmit = async () => {
    const cleanDir = dir.trim().replace(/[\\/]+$/, "");
    let cleanName = fileName.trim();
    if (!cleanDir || !cleanName) {
      toast.warning(t.memories.createModal.validationToast);
      return;
    }
    if (!cleanName.toLowerCase().endsWith(".md")) {
      cleanName = `${cleanName}.md`;
    }
    const sep = cleanDir.includes("/") && !cleanDir.includes("\\") ? "/" : "\\";
    const fullPath = `${cleanDir}${sep}${cleanName}`;

    setBusy(true);
    try {
      const heading = cleanName.replace(/\.md$/i, "");
      const created = await hubApi.saveMemory(vendor, fullPath, `# ${heading}\n\n`);
      toast.success(t.memories.createModal.createdToast);
      onCreated(created);
      onClose();
    } catch (e: unknown) {
      toast.error((e as Error).message);
    } finally {
      setBusy(false);
    }
  };

  return (
    <Modal
      open={open}
      onClose={onClose}
      title={t.memories.createModal.title}
      icon={<FilePlus2 size={16} color="var(--accent)" />}
      size="md"
      footer={
        <>
          <Button variant="secondary" onClick={onClose}>
            {t.common.cancel}
          </Button>
          <Button variant="primary" loading={busy} onClick={handleSubmit}>
            {t.common.create}
          </Button>
        </>
      }
    >
      <div className="ui-field">
        <label className="ui-field-label">{t.memories.createModal.vendorLabel}</label>
        <select
          className="ui-select"
          value={vendor}
          onChange={(e) => setVendor(e.target.value as Vendor)}
        >
          {vendorIds.map((v) => (
            <option key={v} value={v}>
              {getVendorMeta(v).name}
            </option>
          ))}
        </select>
      </div>

      <div className="ui-field">
        <label className="ui-field-label">{t.memories.createModal.dirLabel}</label>
        <input
          className="ui-input"
          value={dir}
          onChange={(e) => setDir(e.target.value)}
          placeholder={t.memories.createModal.dirPlaceholder}
        />
      </div>

      <div className="ui-field">
        <label className="ui-field-label">{t.memories.createModal.fileNameLabel}</label>
        <input
          className="ui-input"
          value={fileName}
          onChange={(e) => setFileName(e.target.value)}
          placeholder={t.memories.createModal.fileNamePlaceholder}
        />
      </div>
    </Modal>
  );
}
