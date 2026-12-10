import { useEffect, useRef, useState, type ReactNode } from "react";
import {
  Blocks,
  BookOpen,
  Check,
  Languages,
  Layers,
  MessageSquare,
  Moon,
  Palette,
  RefreshCw,
  ScrollText,
  ShieldCheck,
  SlidersHorizontal,
  Sun,
} from "lucide-react";
import { useI18n } from "../../i18n/I18nProvider";
import { SUPPORTED_LOCALES } from "../../i18n/types";
import { useTheme, type AccentPreset, type DensityMode, type ThemeMode } from "../../theme/ThemeProvider";
import type { TabId } from "./navigation";

export function ActivityBar({
  activeTab,
  onSelectTab,
  reindexing,
  onReindex,
}: {
  activeTab: TabId;
  onSelectTab: (tab: TabId) => void;
  reindexing: boolean;
  onReindex: () => void;
}) {
  const { t, locale, setLocale } = useI18n();
  const { mode, setMode, density, setDensity, accent, setAccent } = useTheme();
  const [openMenu, setOpenMenu] = useState<"appearance" | "language" | null>(null);
  const railRef = useRef<HTMLElement | null>(null);

  useEffect(() => {
    if (!openMenu) return;
    const handlePointerDown = (e: MouseEvent) => {
      if (railRef.current && !railRef.current.contains(e.target as Node)) {
        setOpenMenu(null);
      }
    };
    const handleKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setOpenMenu(null);
    };
    window.addEventListener("mousedown", handlePointerDown);
    window.addEventListener("keydown", handleKey);
    return () => {
      window.removeEventListener("mousedown", handlePointerDown);
      window.removeEventListener("keydown", handleKey);
    };
  }, [openMenu]);

  const navItems: Array<{ id: TabId; label: string; icon: ReactNode }> = [
    { id: "sessions", label: t.app.nav.sessions, icon: <MessageSquare size={18} /> },
    { id: "memories", label: t.app.nav.memories, icon: <BookOpen size={18} /> },
    { id: "extensions", label: t.app.nav.extensions, icon: <Blocks size={18} /> },
    { id: "preferences", label: t.app.nav.preferences, icon: <SlidersHorizontal size={18} /> },
    { id: "system", label: t.app.nav.system, icon: <ShieldCheck size={18} /> },
    { id: "logs", label: t.app.nav.logs, icon: <ScrollText size={18} /> },
  ];

  const currentLocaleMeta = SUPPORTED_LOCALES.find((l) => l.id === locale) || SUPPORTED_LOCALES[0];

  return (
    <nav className="ah-rail" ref={railRef}>
      <div className="ah-rail-item-wrap">
        <div className="ah-brand-mark">
          <Layers size={18} />
        </div>
        <div className="ah-rail-tooltip">{t.app.windowTitle}</div>
      </div>

      <div className="ah-rail-divider" />

      {navItems.map((item) => {
        const active = activeTab === item.id;
        return (
          <div key={item.id} className="ah-rail-item-wrap">
            {active && <span className="ah-rail-indicator" />}
            <button
              type="button"
              className={`ah-rail-btn ${active ? "is-active" : ""}`}
              aria-label={item.label}
              onClick={() => {
                setOpenMenu(null);
                onSelectTab(item.id);
              }}
            >
              {item.icon}
            </button>
            <div className="ah-rail-tooltip">{item.label}</div>
          </div>
        );
      })}

      <div className="ah-rail-spacer" />

      {/* Reindex Local Sessions */}
      <div className="ah-rail-item-wrap">
        <button
          type="button"
          className="ah-rail-btn"
          aria-label={reindexing ? t.app.actions.reindexing : t.app.actions.reindex}
          disabled={reindexing}
          onClick={onReindex}
        >
          <RefreshCw size={17} className={reindexing ? "spin" : ""} />
        </button>
        <div className="ah-rail-tooltip">
          {reindexing ? t.app.actions.reindexing : t.app.actions.reindex}
        </div>
      </div>

      {/* Modular Appearance & Density Customizer */}
      <div className="ah-rail-item-wrap">
        <button
          type="button"
          className={`ah-rail-btn ${openMenu === "appearance" ? "is-active" : ""}`}
          aria-label={t.app.actions.appearance}
          onClick={() => setOpenMenu((cur) => (cur === "appearance" ? null : "appearance"))}
        >
          <Palette size={17} />
        </button>
        {openMenu !== "appearance" && <div className="ah-rail-tooltip">{t.app.actions.appearance}</div>}

        {openMenu === "appearance" && (
          <div className="ah-rail-popover">
            <div className="ah-popover-section-label">{t.app.appearance.themeLabel}</div>
            {(
              [
                { id: "dark", label: t.app.appearance.dark, icon: <Moon size={13} /> },
                { id: "light", label: t.app.appearance.light, icon: <Sun size={13} /> },
              ] as Array<{ id: ThemeMode; label: string; icon: ReactNode }>
            ).map((opt) => (
              <button
                key={opt.id}
                type="button"
                className={`ah-popover-option ${mode === opt.id ? "is-selected" : ""}`}
                onClick={() => setMode(opt.id)}
              >
                <span style={{ display: "inline-flex", alignItems: "center", gap: 7 }}>
                  {opt.icon}
                  {opt.label}
                </span>
                {mode === opt.id && <Check size={13} />}
              </button>
            ))}

            <div className="ah-popover-section-label" style={{ marginTop: 4 }}>
              {t.app.appearance.densityLabel}
            </div>
            {(
              [
                { id: "comfortable", label: t.app.appearance.comfortable },
                { id: "compact", label: t.app.appearance.compact },
              ] as Array<{ id: DensityMode; label: string }>
            ).map((opt) => (
              <button
                key={opt.id}
                type="button"
                className={`ah-popover-option ${density === opt.id ? "is-selected" : ""}`}
                onClick={() => setDensity(opt.id)}
              >
                <span>{opt.label}</span>
                {density === opt.id && <Check size={13} />}
              </button>
            ))}

            <div className="ah-popover-section-label" style={{ marginTop: 4 }}>
              {t.app.appearance.accentLabel}
            </div>
            {(
              [
                { id: "indigo", label: t.app.appearance.indigo, swatch: "#6366f1" },
                { id: "sky", label: t.app.appearance.sky, swatch: "#3b82f6" },
                { id: "emerald", label: t.app.appearance.emerald, swatch: "#10b981" },
              ] as Array<{ id: AccentPreset; label: string; swatch: string }>
            ).map((opt) => (
              <button
                key={opt.id}
                type="button"
                className={`ah-popover-option ${accent === opt.id ? "is-selected" : ""}`}
                onClick={() => setAccent(opt.id)}
              >
                <span style={{ display: "inline-flex", alignItems: "center", gap: 7 }}>
                  <span
                    style={{
                      width: 10,
                      height: 10,
                      borderRadius: "50%",
                      background: opt.swatch,
                      display: "inline-block",
                    }}
                  />
                  {opt.label}
                </span>
                {accent === opt.id && <Check size={13} />}
              </button>
            ))}
          </div>
        )}
      </div>

      {/* 5-Language Switcher */}
      <div className="ah-rail-item-wrap">
        <button
          type="button"
          className={`ah-rail-btn ${openMenu === "language" ? "is-active" : ""}`}
          aria-label={t.app.actions.language}
          onClick={() => setOpenMenu((cur) => (cur === "language" ? null : "language"))}
        >
          <span style={{ fontSize: 11.5, fontWeight: 700 }}>{currentLocaleMeta.shortBadge}</span>
        </button>
        {openMenu !== "language" && (
          <div className="ah-rail-tooltip">
            {t.app.actions.language}: {currentLocaleMeta.nativeName}
          </div>
        )}

        {openMenu === "language" && (
          <div className="ah-rail-popover">
            <div className="ah-popover-section-label" style={{ display: "flex", alignItems: "center", gap: 5 }}>
              <Languages size={12} />
              <span>{t.app.actions.language}</span>
            </div>
            {SUPPORTED_LOCALES.map((loc) => (
              <button
                key={loc.id}
                type="button"
                className={`ah-popover-option ${locale === loc.id ? "is-selected" : ""}`}
                onClick={() => {
                  setLocale(loc.id);
                  setOpenMenu(null);
                }}
              >
                <span>{loc.nativeName}</span>
                {locale === loc.id && <Check size={13} />}
              </button>
            ))}
          </div>
        )}
      </div>
    </nav>
  );
}
