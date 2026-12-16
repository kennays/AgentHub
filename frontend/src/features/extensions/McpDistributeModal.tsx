import { useEffect, useState } from "react";
import { Server } from "lucide-react";
import { hubApi } from "../../api/client";
import type { Vendor } from "../../api/types";
import { Button, Modal, useToast, VendorTargetPicker } from "../../components/ui";
import { useI18n } from "../../i18n/I18nProvider";
import { useVendorIds } from "../../theme/vendors";

export function McpDistributeModal({
  open,
  onClose,
  onSaved,
}: {
  open: boolean;
  onClose: () => void;
  onSaved: () => void;
}) {
  const { t } = useI18n();
  const toast = useToast();
  const vendorIds = useVendorIds();

  const [name, setName] = useState("");
  const [transport, setTransport] = useState<"stdio" | "http">("stdio");
  const [cmd, setCmd] = useState("");
  const [url, setUrl] = useState("");
  const [targets, setTargets] = useState<Vendor[]>(() => [...vendorIds]);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (!open) return;
    setName("");
    setTransport("stdio");
    setCmd("");
    setUrl("");
    setTargets([...vendorIds]);
  }, [open, vendorIds]);

  const handleSubmit = async () => {
    const endpointReady = transport === "http" ? Boolean(url.trim()) : Boolean(cmd.trim());
    if (!name.trim() || !endpointReady || targets.length === 0) {
      toast.warning(t.extensions.mcpModal.validationToast);
      return;
    }

    const cfg: Record<string, unknown> = { transport };
    if (transport === "http") {
      cfg.url = url.trim();
    } else {
      const parts = cmd.trim().split(/\s+/).filter(Boolean);
      cfg.command = parts[0] || "";
      cfg.args = parts.slice(1);
    }

    setBusy(true);
    try {
      await hubApi.distributeMcpServer(name.trim(), cfg, targets);
      toast.success(t.extensions.mcpModal.savedToast);
      onSaved();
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
      title={t.extensions.mcpModal.title}
      icon={<Server size={16} color="var(--accent)" />}
      size="md"
      footer={
        <>
          <Button variant="secondary" onClick={onClose}>
            {t.common.cancel}
          </Button>
          <Button variant="primary" loading={busy} onClick={handleSubmit}>
            {t.extensions.mcpModal.submitBtn}
          </Button>
        </>
      }
    >
      <div className="ui-field">
        <label className="ui-field-label">{t.extensions.mcpModal.nameLabel}</label>
        <input
          className="ui-input"
          value={name}
          onChange={(e) => setName(e.target.value)}
          placeholder={t.extensions.mcpModal.namePlaceholder}
        />
      </div>

      <div className="ui-field">
        <label className="ui-field-label">{t.extensions.mcpModal.transportLabel}</label>
        <select
          className="ui-select"
          value={transport}
          onChange={(e) => setTransport(e.target.value as "stdio" | "http")}
        >
          <option value="stdio">{t.extensions.mcpModal.transportStdio}</option>
          <option value="http">{t.extensions.mcpModal.transportHttp}</option>
        </select>
      </div>

      {transport === "stdio" ? (
        <div className="ui-field">
          <label className="ui-field-label">{t.extensions.mcpModal.cmdLabel}</label>
          <input
            className="ui-input"
            value={cmd}
            onChange={(e) => setCmd(e.target.value)}
            placeholder={t.extensions.mcpModal.cmdPlaceholder}
          />
        </div>
      ) : (
        <div className="ui-field">
          <label className="ui-field-label">{t.extensions.mcpModal.urlLabel}</label>
          <input
            className="ui-input"
            value={url}
            onChange={(e) => setUrl(e.target.value)}
            placeholder={t.extensions.mcpModal.urlPlaceholder}
          />
        </div>
      )}

      <div className="ui-field">
        <label className="ui-field-label">{t.extensions.mcpModal.targetsLabel}</label>
        <VendorTargetPicker selected={targets} onChange={setTargets} />
      </div>
    </Modal>
  );
}
