import { useEffect, useState } from "react";
import { Share2 } from "lucide-react";
import { hubApi } from "../../api/client";
import type { Vendor } from "../../api/types";
import { Button, Modal, useToast, VendorTargetPicker } from "../../components/ui";
import { useI18n } from "../../i18n/I18nProvider";
import { useVendorIds } from "../../theme/vendors";

export function SkillDistributeModal({
  open,
  initialName,
  initialContent,
  onClose,
  onSaved,
}: {
  open: boolean;
  initialName: string;
  initialContent: string;
  onClose: () => void;
  onSaved: () => void;
}) {
  const { t } = useI18n();
  const toast = useToast();
  const vendorIds = useVendorIds();

  const [name, setName] = useState(initialName);
  const [content, setContent] = useState(initialContent);
  const [targets, setTargets] = useState<Vendor[]>(() => [...vendorIds]);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (!open) return;
    setName(initialName);
    setContent(initialContent || t.extensions.skillModal.defaultTemplate);
    setTargets([...vendorIds]);
  }, [open, initialName, initialContent, t.extensions.skillModal.defaultTemplate, vendorIds]);

  const handleSubmit = async () => {
    if (!name.trim() || targets.length === 0) {
      toast.warning(t.extensions.skillModal.validationToast);
      return;
    }
    setBusy(true);
    try {
      await hubApi.distributeSkill(name.trim(), content, targets);
      toast.success(t.extensions.skillModal.savedToast);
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
      title={t.extensions.skillModal.title}
      icon={<Share2 size={16} color="var(--accent)" />}
      size="lg"
      footer={
        <>
          <Button variant="secondary" onClick={onClose}>
            {t.common.cancel}
          </Button>
          <Button variant="primary" loading={busy} onClick={handleSubmit}>
            {t.extensions.skillModal.submitBtn}
          </Button>
        </>
      }
    >
      <div className="ui-field">
        <label className="ui-field-label">{t.extensions.skillModal.nameLabel}</label>
        <input
          className="ui-input"
          value={name}
          onChange={(e) => setName(e.target.value)}
          placeholder={t.extensions.skillModal.namePlaceholder}
        />
      </div>

      <div className="ui-field">
        <label className="ui-field-label">{t.extensions.skillModal.targetsLabel}</label>
        <VendorTargetPicker selected={targets} onChange={setTargets} />
      </div>

      <div className="ui-field">
        <label className="ui-field-label">{t.extensions.skillModal.contentLabel}</label>
        <textarea
          className="ui-textarea"
          rows={13}
          value={content}
          onChange={(e) => setContent(e.target.value)}
        />
      </div>
    </Modal>
  );
}
