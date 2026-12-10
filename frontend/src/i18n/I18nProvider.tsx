import { createContext, useCallback, useContext, useEffect, useMemo, useState, type ReactNode } from "react";
import { enUS } from "./locales/en-US";
import { jaJP } from "./locales/ja-JP";
import { koKR } from "./locales/ko-KR";
import { zhCN } from "./locales/zh-CN";
import { zhTW } from "./locales/zh-TW";
import { SUPPORTED_LOCALES, type LocaleId, type TranslationSchema } from "./types";

const DICTIONARIES: Record<LocaleId, TranslationSchema> = {
  "zh-CN": zhCN,
  "en-US": enUS,
  "zh-TW": zhTW,
  "ja-JP": jaJP,
  "ko-KR": koKR,
};

const STORAGE_KEY = "agenthub.locale";

function detectInitialLocale(): LocaleId {
  try {
    const saved = localStorage.getItem(STORAGE_KEY) as LocaleId | null;
    if (saved && saved in DICTIONARIES) {
      return saved;
    }
  } catch {
    // ignore storage errors
  }
  const nav = (typeof navigator !== "undefined" ? navigator.language : "zh-CN").toLowerCase();
  if (nav.startsWith("zh-tw") || nav.startsWith("zh-hk") || nav.startsWith("zh-hant")) return "zh-TW";
  if (nav.startsWith("zh")) return "zh-CN";
  if (nav.startsWith("ja")) return "ja-JP";
  if (nav.startsWith("ko")) return "ko-KR";
  return "en-US";
}

export function interpolate(template: string, params?: Record<string, string | number>): string {
  if (!params) return template;
  return template.replace(/\{(\w+)\}/g, (_, key: string) =>
    params[key] !== undefined ? String(params[key]) : `{${key}}`,
  );
}

interface I18nContextValue {
  locale: LocaleId;
  setLocale: (next: LocaleId) => void;
  t: TranslationSchema;
  fmt: (template: string, params?: Record<string, string | number>) => string;
  formatShortTime: (iso?: string | null) => string;
  formatBytes: (bytes: number) => string;
  normalizeProjectLabel: (raw?: string | null) => string;
}

const I18nContext = createContext<I18nContextValue | null>(null);

export function I18nProvider({ children }: { children: ReactNode }) {
  const [locale, setLocaleState] = useState<LocaleId>(detectInitialLocale);
  const dict = DICTIONARIES[locale] || zhCN;

  useEffect(() => {
    const meta = SUPPORTED_LOCALES.find((item) => item.id === locale);
    document.documentElement.setAttribute("lang", meta?.htmlLang || locale);
    document.title = dict.app.windowTitle;
    try {
      localStorage.setItem(STORAGE_KEY, locale);
    } catch {
      // ignore
    }
  }, [locale, dict.app.windowTitle]);

  const formatShortTime = useCallback(
    (iso?: string | null): string => {
      if (!iso) return "";
      try {
        const d = new Date(iso);
        if (Number.isNaN(d.getTime())) return iso.slice(0, 16);
        return new Intl.DateTimeFormat(locale, {
          month: "2-digit",
          day: "2-digit",
          hour: "2-digit",
          minute: "2-digit",
          hour12: false,
        }).format(d);
      } catch {
        return iso.slice(0, 16);
      }
    },
    [locale],
  );

  const formatBytes = useCallback((bytes: number): string => {
    if (bytes < 1024) return `${bytes} B`;
    if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
    return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
  }, []);

  const normalizeProjectLabel = useCallback(
    (raw?: string | null): string => {
      if (!raw || raw === "未绑定" || raw === "未绑定目录") {
        return dict.common.unbound;
      }
      if (raw === "全局" || raw === "global") {
        return dict.common.globalScope;
      }
      return raw;
    },
    [dict.common.unbound, dict.common.globalScope],
  );

  const value = useMemo<I18nContextValue>(
    () => ({
      locale,
      setLocale: setLocaleState,
      t: dict,
      fmt: interpolate,
      formatShortTime,
      formatBytes,
      normalizeProjectLabel,
    }),
    [locale, dict, formatShortTime, formatBytes, normalizeProjectLabel],
  );

  return <I18nContext.Provider value={value}>{children}</I18nContext.Provider>;
}

export function useI18n(): I18nContextValue {
  const ctx = useContext(I18nContext);
  if (!ctx) {
    throw new Error("useI18n must be used within I18nProvider");
  }
  return ctx;
}
