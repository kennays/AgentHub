import { useEffect, useState } from "react";
import { AlertTriangle, ArrowRight, ArrowRightLeft, CheckCircle2, Info } from "lucide-react";
import { hubApi } from "../../api/client";
import type { MigrationResult, SessionDetail, TargetSurface, Vendor } from "../../api/types";
import {
  Badge,
  Button,
  CopyBlock,
  Modal,
  SegmentedControl,
  Switch,
  useToast,
  VendorBadge,
} from "../../components/ui";
import { useI18n } from "../../i18n/I18nProvider";
import { getVendorMeta, useVendorIds } from "../../theme/vendors";

function buildDefaultTitle(src: Vendor, dst: Vendor, rawTitle: string): string {
  return `[${getVendorMeta(src).shortName} -> ${getVendorMeta(dst).shortName}] ${rawTitle}`;
}

export function MigrateModal({
  open,
  session,
  onClose,
  onMigrated,
}: {
  open: boolean;
  session: SessionDetail | null;
  onClose: () => void;
  onMigrated: () => void;
}) {
  const { t, fmt } = useI18n();
  const toast = useToast();
  const vendorIds = useVendorIds();

  const [targetVendor, setTargetVendor] = useState<Vendor>("claude");
  const [targetSurface, setTargetSurface] = useState<TargetSurface>("both");
  const [cwd, setCwd] = useState<string>("");
  const [customTitle, setCustomTitle] = useState<string>("");
  const [keepThinking, setKeepThinking] = useState<boolean>(true);
  const [translateTools, setTranslateTools] = useState<boolean>(true);
  const [busy, setBusy] = useState<boolean>(false);
  const [result, setResult] = useState<MigrationResult | null>(null);

  useEffect(() => {
    if (!open || !session) return;
    const candidates = vendorIds.filter((v) => v !== session.vendor);
    const first = candidates[0] || "claude";
    setTargetVendor(first);
    setTargetSurface("both");
    setCwd((session.project_path || "").replace(/\//g, "\\"));
    setCustomTitle(buildDefaultTitle(session.vendor, first, session.title));
    setResult(null);
  }, [open, session, vendorIds]);

  if (!session) return null;

  const availableTargets = vendorIds.filter((v) => v !== session.vendor);

  const handleTargetVendorChange = (nextVendor: Vendor) => {
    const prevAuto = buildDefaultTitle(session.vendor, targetVendor, session.title);
    setTargetVendor(nextVendor);
    if (!customTitle.trim() || customTitle === prevAuto) {
      setCustomTitle(buildDefaultTitle(session.vendor, nextVendor, session.title));
    }
  };

  const handleSubmit = async () => {
    setBusy(true);
    try {
      const res = await hubApi.migrateSession({
        source_vendor: session.vendor,
        source_session_id: session.id,
        target_vendor: targetVendor,
        target_surface: targetSurface,
        target_cwd: cwd.trim() || null,
        preserve_thinking: keepThinking,
        translate_tools: translateTools,
        custom_title: customTitle.trim() || null,
      });
      setResult(res);
      toast.success(
        fmt(t.sessions.migrate.migratedToast, {
          vendor: getVendorMeta(res.target_vendor).name,
        }),
      );
      onMigrated();
    } catch (e: unknown) {
      toast.error(fmt(t.sessions.migrate.migrateFailedToast, { error: (e as Error).message }));
    } finally {
      setBusy(false);
    }
  };

  const surfaceLabel = (s?: TargetSurface) => {
    const val = s || "both";
    if (val === "desktop") return t.sessions.migrate.surfaceDesktop;
    if (val === "cli") return t.sessions.migrate.surfaceCli;
    return t.sessions.migrate.surfaceBoth;
  };

  return (
    <Modal
      open={open}
      onClose={onClose}
      title={t.sessions.migrate.modalTitle}
      icon={<ArrowRightLeft size={16} color="var(--accent)" />}
      size="lg"
      footer={
        <>
          <Button variant="secondary" onClick={onClose}>
            {t.common.close}
          </Button>
          <Button variant="primary" loading={busy} onClick={handleSubmit}>
            {busy ? t.sessions.migrate.submittingBtn : t.sessions.migrate.submitBtn}
          </Button>
        </>
      }
    >
      {/* Visual Star-Topology Banner */}
      <div className="ah-flow-topology">
        <div className="ah-flow-node">
          <span className="ah-flow-node-label">{t.sessions.migrate.sourceNode}</span>
          <div>
            <VendorBadge vendor={session.vendor} />
          </div>
        </div>
        <ArrowRight size={15} color="var(--text-tertiary)" style={{ flexShrink: 0 }} />
        <div className="ah-flow-node" style={{ alignItems: "center" }}>
          <span className="ah-flow-node-label">{t.sessions.migrate.irNode}</span>
          <Badge tone="accent" mono>
            IR · {session.event_count} events
          </Badge>
        </div>
        <ArrowRight size={15} color="var(--text-tertiary)" style={{ flexShrink: 0 }} />
        <div className="ah-flow-node" style={{ alignItems: "flex-end" }}>
          <span className="ah-flow-node-label">{t.sessions.migrate.targetNode}</span>
          <div>
            <VendorBadge vendor={targetVendor} />
          </div>
        </div>
      </div>

      {/* Target Platform */}
      <div className="ui-field">
        <label className="ui-field-label">{t.sessions.migrate.targetVendorLabel}</label>
        <select
          className="ui-select"
          value={targetVendor}
          onChange={(e) => handleTargetVendorChange(e.target.value as Vendor)}
        >
          {availableTargets.map((v) => (
            <option key={v} value={v}>
              {getVendorMeta(v).name}
            </option>
          ))}
        </select>
      </div>

      {/* Target Surface (Segmented Control fixing previous unstyled .pill bug) */}
      <div className="ui-field">
        <label className="ui-field-label">{t.sessions.migrate.targetSurfaceLabel}</label>
        <SegmentedControl<TargetSurface>
          fullWidth
          value={targetSurface}
          onChange={setTargetSurface}
          options={[
            { value: "both", label: t.sessions.migrate.surfaceBoth },
            { value: "desktop", label: t.sessions.migrate.surfaceDesktop },
            { value: "cli", label: t.sessions.migrate.surfaceCli },
          ]}
        />
        <div className="ui-field-hint">
          {targetSurface === "both" && t.sessions.migrate.surfaceDescBoth}
          {targetSurface === "desktop" && t.sessions.migrate.surfaceDescDesktop}
          {targetSurface === "cli" && t.sessions.migrate.surfaceDescCli}
        </div>
      </div>

      {/* Target Workspace Path */}
      <div className="ui-field">
        <label className="ui-field-label">{t.sessions.migrate.cwdLabel}</label>
        <input
          className="ui-input"
          value={cwd}
          onChange={(e) => setCwd(e.target.value)}
          placeholder={t.sessions.migrate.cwdPlaceholder}
        />
      </div>

      {/* Migrated Session Title */}
      <div className="ui-field">
        <label className="ui-field-label">{t.sessions.migrate.titleLabel}</label>
        <input
          className="ui-input"
          value={customTitle}
          onChange={(e) => setCustomTitle(e.target.value)}
        />
      </div>

      {/* Semantic Conversion Switches */}
      <div style={{ display: "flex", flexDirection: "column", gap: 9, paddingTop: 2 }}>
        <Switch
          checked={keepThinking}
          onChange={setKeepThinking}
          label={t.sessions.migrate.keepThinking}
        />
        <Switch
          checked={translateTools}
          onChange={setTranslateTools}
          label={t.sessions.migrate.translateTools}
        />
      </div>

      {/* Migration Result Feedback */}
      {result && (
        <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
          <div className="ui-callout ui-callout-success">
            <CheckCircle2 size={16} color="var(--success-text)" style={{ flexShrink: 0, marginTop: 2 }} />
            <div style={{ display: "flex", flexDirection: "column", gap: 4, minWidth: 0, flex: 1 }}>
              <strong style={{ color: "var(--success-text)" }}>
                {fmt(t.sessions.migrate.resultTitle, {
                  surface: surfaceLabel(result.target_surface),
                })}
              </strong>
              <div className="tabular-nums">
                {fmt(t.sessions.migrate.resultStats, {
                  events: result.events_migrated,
                  thinking: result.thinking_blocks_migrated,
                  tools: result.tool_calls_translated,
                })}
                {(result.media_migrated || 0) > 0 &&
                  fmt(t.sessions.migrate.resultMedia, { count: result.media_migrated || 0 })}
                {(result.external_outputs_relocated || 0) > 0 &&
                  fmt(t.sessions.migrate.resultExternal, {
                    count: result.external_outputs_relocated || 0,
                  })}
              </div>
              <div style={{ wordBreak: "break-all", fontFamily: "var(--font-mono)", fontSize: 11 }}>
                {fmt(t.sessions.migrate.targetFile, { path: result.target_path })}
              </div>
            </div>
          </div>

          {result.warnings && result.warnings.length > 0 && (
            <div className="ui-callout ui-callout-warning">
              <AlertTriangle size={15} color="var(--warning-text)" style={{ flexShrink: 0, marginTop: 2 }} />
              <div style={{ flex: 1 }}>
                <strong>{t.sessions.migrate.warningsTitle}</strong>
                <ul style={{ margin: "4px 0 0", paddingLeft: 18 }}>
                  {result.warnings.map((w, idx) => (
                    <li key={idx}>{w}</li>
                  ))}
                </ul>
              </div>
            </div>
          )}

          {(result.target_surface || "both") !== "cli" && (
            <div className="ui-callout ui-callout-info">
              <Info size={15} color="var(--accent)" style={{ flexShrink: 0, marginTop: 2 }} />
              <div>
                <strong>{t.sessions.migrate.desktopHintTitle}</strong>
                {result.target_vendor === "antigravity"
                  ? t.sessions.migrate.desktopHintAntigravity
                  : fmt(t.sessions.migrate.desktopHintGeneral, {
                      vendor: getVendorMeta(result.target_vendor).name,
                    })}
              </div>
            </div>
          )}

          {(result.target_surface || "both") !== "desktop" && result.resume_command && (
            <div className="ui-field">
              <label className="ui-field-label">{t.sessions.migrate.resumeCmdLabel}</label>
              <CopyBlock text={result.resume_command} />
            </div>
          )}
        </div>
      )}
    </Modal>
  );
}
