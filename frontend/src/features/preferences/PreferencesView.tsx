import { useEffect, useMemo, useState } from "react";
import { AlertTriangle, Globe, Loader2, Radio, RefreshCw, SlidersHorizontal } from "lucide-react";
import { hubApi } from "../../api/client";
import { useRealtimeEvents } from "../../api/realtime";
import type { Vendor, VendorPreferences } from "../../api/types";
import { Button, useToast, VendorTargetPicker } from "../../components/ui";
import { useI18n } from "../../i18n/I18nProvider";
import { getVendorMeta, KNOWN_VENDORS } from "../../theme/vendors";
import { VendorPreferenceCard } from "./VendorPreferenceCard";

export function PreferencesView() {
  const { t, fmt } = useI18n();
  const toast = useToast();

  const [prefs, setPrefs] = useState<Record<Vendor, VendorPreferences> | null>(null);
  const [globalInstr, setGlobalInstr] = useState<string>("");
  const [baselineInstr, setBaselineInstr] = useState<string>("");
  const [externalInstr, setExternalInstr] = useState<string | null>(null);
  const [targets, setTargets] = useState<Vendor[]>([...KNOWN_VENDORS]);
  const [broadcasting, setBroadcasting] = useState<boolean>(false);

  const isInstrDirty = globalInstr !== baselineInstr;

  const extractDiskInstr = (data: Record<Vendor, VendorPreferences>): string =>
    data.codex?.instructions_content ||
    data.claude?.instructions_content ||
    data.antigravity?.instructions_content ||
    "";

  const reload = async () => {
    try {
      const data = await hubApi.getPreferences();
      setPrefs(data);
      const diskInstr = extractDiskInstr(data);
      setGlobalInstr(diskInstr);
      setBaselineInstr(diskInstr);
      setExternalInstr(null);
    } catch (e: unknown) {
      toast.error((e as Error).message);
    }
  };

  useEffect(() => {
    reload();
  }, []);

  useRealtimeEvents((ev) => {
    if (
      ev.type !== "reconnected" &&
      !(ev.type === "config.changed" && ev.payload.categories?.includes("preferences"))
    ) {
      return;
    }
    hubApi
      .getPreferences()
      .then((data) => {
        setPrefs(data);
        const diskInstr = extractDiskInstr(data);
        if (diskInstr !== baselineInstr) {
          if (!isInstrDirty || diskInstr === globalInstr) {
            setGlobalInstr(diskInstr);
            setBaselineInstr(diskInstr);
            setExternalInstr(null);
          } else {
            setExternalInstr(diskInstr);
          }
        }
      })
      .catch(() => {});
  });

  const byteCount = useMemo(() => new TextEncoder().encode(globalInstr).length, [globalInstr]);

  const handleBroadcast = async () => {
    if (targets.length === 0) {
      toast.warning(t.preferences.broadcast.selectWarning);
      return;
    }
    setBroadcasting(true);
    try {
      await hubApi.broadcastInstructions(globalInstr, targets);
      toast.success(
        fmt(t.preferences.broadcast.successToast, {
          vendors: targets.map((v) => getVendorMeta(v).name).join(", "),
        }),
      );
      await reload();
    } catch (e: unknown) {
      toast.error((e as Error).message);
    } finally {
      setBroadcasting(false);
    }
  };

  if (!prefs) {
    return (
      <main className="ah-canvas">
        <div className="ui-empty">
          <Loader2 size={22} className="spin" color="var(--accent)" />
          <div className="ui-empty-desc">{t.preferences.loading}</div>
        </div>
      </main>
    );
  }

  return (
    <main className="ah-canvas">
      <header className="ah-canvas-header">
        <div className="ah-canvas-title-row">
          <SlidersHorizontal size={16} color="var(--accent)" />
          <span className="ah-canvas-title">{t.preferences.headerTitle}</span>
        </div>
      </header>

      <div className="ah-canvas-scroll">
        <div className="ah-stack">
          {/* Global Instructions Broadcast */}
          <div className="ui-card">
            <div className="ui-card-header">
              <div style={{ display: "flex", flexDirection: "column", gap: 4 }}>
                <div className="ui-card-title">
                  <Globe size={15} color="var(--accent)" />
                  <span>{t.preferences.broadcast.title}</span>
                </div>
                <div className="ui-card-desc">{t.preferences.broadcast.desc}</div>
              </div>
              <Button
                variant="primary"
                icon={<Radio size={13} />}
                loading={broadcasting}
                onClick={handleBroadcast}
              >
                {t.preferences.broadcast.submitBtn}
              </Button>
            </div>

            <div className="ui-field">
              <label className="ui-field-label">{t.preferences.broadcast.targetsLabel}</label>
              <VendorTargetPicker selected={targets} onChange={setTargets} />
            </div>

            {externalInstr !== null && (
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
                      setGlobalInstr(externalInstr);
                      setBaselineInstr(externalInstr);
                      setExternalInstr(null);
                    }}
                  >
                    {t.common.reloadFromDisk}
                  </Button>
                  <Button size="sm" variant="secondary" onClick={() => setExternalInstr(null)}>
                    {t.common.keepCurrentEdit}
                  </Button>
                </span>
              </div>
            )}

            <div className="ui-field">
              <textarea
                className="ui-textarea"
                rows={7}
                value={globalInstr}
                onChange={(e) => setGlobalInstr(e.target.value)}
                placeholder={t.preferences.broadcast.placeholder}
              />
              <div className="ui-field-hint tabular-nums">
                {fmt(t.preferences.broadcast.charStats, {
                  bytes: byteCount.toLocaleString(),
                })}
              </div>
            </div>
          </div>

          {/* Per-Vendor Preferences Grid */}
          <div className="ah-card-grid">
            {KNOWN_VENDORS.map((v) => {
              const p = prefs[v];
              if (!p) return null;
              return <VendorPreferenceCard key={v} pref={p} onSaved={reload} />;
            })}
          </div>
        </div>
      </div>
    </main>
  );
}
