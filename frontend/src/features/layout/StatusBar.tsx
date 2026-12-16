import { Activity, Moon, Radio, Sun } from "lucide-react";
import { useRealtimeConnected } from "../../api/realtime";
import type { OverviewStats } from "../../api/types";
import { useI18n } from "../../i18n/I18nProvider";
import { SUPPORTED_LOCALES } from "../../i18n/types";
import { useTheme } from "../../theme/ThemeProvider";
import { getVendorMeta, useVendors } from "../../theme/vendors";
import type { TabId } from "./navigation";

export function StatusBar({
  overview,
  onSelectTab,
}: {
  overview: OverviewStats | null;
  onSelectTab: (tab: TabId) => void;
}) {
  const { t, fmt, locale, setLocale } = useI18n();
  const { mode, toggleMode } = useTheme();
  const liveConnected = useRealtimeConnected();
  useVendors();

  const cycleLocale = () => {
    const idx = SUPPORTED_LOCALES.findIndex((l) => l.id === locale);
    const next = SUPPORTED_LOCALES[(idx + 1) % SUPPORTED_LOCALES.length];
    setLocale(next.id);
  };

  const currentLocaleMeta = SUPPORTED_LOCALES.find((l) => l.id === locale) || SUPPORTED_LOCALES[0];

  const vendorEntries = overview
    ? Object.entries(overview.sessions_by_vendor)
    : [];

  return (
    <footer className="ah-statusbar tabular-nums">
      <div className="ah-statusbar-group">
        <span className="ah-status-item" style={{ color: "var(--text-primary)", fontWeight: 600 }}>
          <span className="ah-status-dot" />
          <span>{t.app.brandName}</span>
          <span style={{ color: "var(--text-tertiary)", fontWeight: 400 }}>· {t.app.statusbar.localFirst}</span>
        </span>

        <span
          className="ah-status-item"
          style={{
            color: liveConnected ? "var(--success-text, #22c55e)" : "var(--warning-text)",
            display: "inline-flex",
            alignItems: "center",
            gap: 4,
          }}
        >
          <Radio size={11} />
          <span>{liveConnected ? t.app.statusbar.liveSyncOn : t.app.statusbar.liveSyncConnecting}</span>
        </span>

        {overview && (
          <>
            <span className="ah-status-item">
              {fmt(t.app.statusbar.sessions, { total: overview.total_sessions })}
              {vendorEntries.length > 0 && (
                <span style={{ display: "inline-flex", gap: 8, marginLeft: 4 }}>
                  {vendorEntries.map(([v, count]) => {
                    const meta = getVendorMeta(v);
                    return (
                      <span key={v} style={{ display: "inline-flex", alignItems: "center", gap: 3 }}>
                        <span
                          style={{
                            width: 5,
                            height: 5,
                            borderRadius: "50%",
                            background: meta.hasBuiltinThemeVars
                              ? `var(--vendor-${v}, var(--vendor-other))`
                              : meta.accentColor,
                          }}
                        />
                        <span>
                          {meta.shortName} {count}
                        </span>
                      </span>
                    );
                  })}
                </span>
              )}
            </span>
            <span className="ah-status-item">{fmt(t.app.statusbar.memories, { count: overview.memories_count })}</span>
            <span className="ah-status-item">{fmt(t.app.statusbar.skills, { count: overview.skills_count })}</span>
            <span className="ah-status-item">{fmt(t.app.statusbar.mcp, { count: overview.mcp_count })}</span>
          </>
        )}
      </div>

      <div className="ah-statusbar-group">
        <button type="button" className="ah-status-btn" onClick={() => onSelectTab("logs")}>
          <Activity size={12} />
          <span>{t.app.statusbar.diagnostics}</span>
        </button>

        <button type="button" className="ah-status-btn" onClick={toggleMode}>
          {mode === "dark" ? <Moon size={12} /> : <Sun size={12} />}
          <span style={{ textTransform: "capitalize" }}>{mode}</span>
        </button>

        <button
          type="button"
          className="ah-status-btn"
          title={t.app.actions.language}
          onClick={cycleLocale}
        >
          <span>{currentLocaleMeta.nativeName}</span>
        </button>
      </div>
    </footer>
  );
}
