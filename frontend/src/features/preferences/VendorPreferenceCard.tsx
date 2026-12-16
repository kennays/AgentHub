import { useEffect, useState } from "react";
import { RefreshCw, Save } from "lucide-react";
import { hubApi } from "../../api/client";
import type { VendorPreferences } from "../../api/types";
import { Badge, Button, useToast, VendorBadge } from "../../components/ui";
import { useI18n } from "../../i18n/I18nProvider";
import { getVendorMeta } from "../../theme/vendors";

export function VendorPreferenceCard({
  pref,
  onSaved,
}: {
  pref: VendorPreferences;
  onSaved: () => void;
}) {
  const { t, fmt } = useI18n();
  const toast = useToast();

  const [baseline, setBaseline] = useState<VendorPreferences>(pref);
  const [externalPref, setExternalPref] = useState<VendorPreferences | null>(null);
  const [model, setModel] = useState(pref.model || "");
  const [effort, setEffort] = useState(pref.reasoning_effort || "");
  const [sandbox, setSandbox] = useState(pref.sandbox_mode || "");
  const [approval, setApproval] = useState(pref.approval_policy || "");
  const [busy, setBusy] = useState(false);

  const isDirty =
    model !== (baseline.model || "") ||
    effort !== (baseline.reasoning_effort || "") ||
    sandbox !== (baseline.sandbox_mode || "") ||
    approval !== (baseline.approval_policy || "");

  const applyFromDisk = (next: VendorPreferences) => {
    setBaseline(next);
    setModel(next.model || "");
    setEffort(next.reasoning_effort || "");
    setSandbox(next.sandbox_mode || "");
    setApproval(next.approval_policy || "");
    setExternalPref(null);
  };

  useEffect(() => {
    const diskChanged =
      (pref.model || "") !== (baseline.model || "") ||
      (pref.reasoning_effort || "") !== (baseline.reasoning_effort || "") ||
      (pref.sandbox_mode || "") !== (baseline.sandbox_mode || "") ||
      (pref.approval_policy || "") !== (baseline.approval_policy || "");

    if (!diskChanged) return;
    const matchesCurrentDraft =
      (pref.model || "") === model &&
      (pref.reasoning_effort || "") === effort &&
      (pref.sandbox_mode || "") === sandbox &&
      (pref.approval_policy || "") === approval;

    if (!isDirty || matchesCurrentDraft) {
      applyFromDisk(pref);
    } else {
      setExternalPref(pref);
    }
  }, [pref, baseline, model, effort, sandbox, approval, isDirty]);

  const handleSave = async () => {
    setBusy(true);
    try {
      const updated = await hubApi.updateVendorPreferences(pref.vendor, {
        model,
        reasoning_effort: effort,
        sandbox_mode: sandbox,
        approval_policy: approval,
      });
      applyFromDisk(updated);
      toast.success(
        fmt(t.preferences.vendorCard.savedToast, {
          vendor: getVendorMeta(pref.vendor).name,
        }),
      );
      onSaved();
    } catch (e: unknown) {
      toast.error((e as Error).message);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="ui-card">
      <div className="ui-card-header">
        <div style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
          <VendorBadge vendor={pref.vendor} />
          {isDirty && <Badge tone="accent">{t.common.unsaved}</Badge>}
        </div>
        <Button
          size="sm"
          variant={isDirty ? "primary" : "secondary"}
          icon={<Save size={12} />}
          loading={busy}
          onClick={handleSave}
        >
          {t.common.save}
        </Button>
      </div>

      <code style={{ fontSize: 11, color: "var(--text-tertiary)", wordBreak: "break-all" }}>
        {pref.config_path}
      </code>

      {externalPref && (
        <div
          className="ui-callout ui-callout-warning"
          style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8, fontSize: 11.5 }}
        >
          <span>{t.common.externalDiskUpdated}</span>
          <Button size="sm" icon={<RefreshCw size={11} />} onClick={() => applyFromDisk(externalPref)}>
            {t.common.reloadFromDisk}
          </Button>
        </div>
      )}

      <div className="ui-field">
        <label className="ui-field-label">{t.preferences.vendorCard.defaultModel}</label>
        <input className="ui-input" value={model} onChange={(e) => setModel(e.target.value)} />
      </div>

      <div className="ui-field">
        <label className="ui-field-label">{t.preferences.vendorCard.reasoningEffort}</label>
        <input className="ui-input" value={effort} onChange={(e) => setEffort(e.target.value)} />
      </div>

      <div className="ui-field">
        <label className="ui-field-label">{t.preferences.vendorCard.sandboxMode}</label>
        <input className="ui-input" value={sandbox} onChange={(e) => setSandbox(e.target.value)} />
      </div>

      <div className="ui-field">
        <label className="ui-field-label">{t.preferences.vendorCard.approvalPolicy}</label>
        <input className="ui-input" value={approval} onChange={(e) => setApproval(e.target.value)} />
      </div>
    </div>
  );
}
