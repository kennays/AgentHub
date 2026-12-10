/**
 * Modular Theme & Visual Preset Provider.
 * Decouples color mode (dark / light), UI density (comfortable / compact),
 * and brand accent (indigo / sky / emerald) with localStorage persistence.
 */

import { createContext, useContext, useEffect, useMemo, useState, type ReactNode } from "react";

export type ThemeMode = "dark" | "light";
export type DensityMode = "comfortable" | "compact";
export type AccentPreset = "indigo" | "sky" | "emerald";

interface ThemeContextValue {
  mode: ThemeMode;
  density: DensityMode;
  accent: AccentPreset;
  setMode: (mode: ThemeMode) => void;
  toggleMode: () => void;
  setDensity: (density: DensityMode) => void;
  setAccent: (accent: AccentPreset) => void;
}

const STORAGE_KEYS = {
  mode: "agenthub.theme.mode",
  density: "agenthub.theme.density",
  accent: "agenthub.theme.accent",
} as const;

const ThemeContext = createContext<ThemeContextValue | null>(null);

function readStored<T extends string>(key: string, allowed: readonly T[], fallback: T): T {
  try {
    const raw = localStorage.getItem(key) as T | null;
    if (raw && allowed.includes(raw)) return raw;
  } catch {
    // ignore storage errors
  }
  return fallback;
}

export function ThemeProvider({ children }: { children: ReactNode }) {
  const [mode, setModeState] = useState<ThemeMode>(() =>
    readStored(STORAGE_KEYS.mode, ["dark", "light"] as const, "dark"),
  );
  const [density, setDensityState] = useState<DensityMode>(() =>
    readStored(STORAGE_KEYS.density, ["comfortable", "compact"] as const, "comfortable"),
  );
  const [accent, setAccentState] = useState<AccentPreset>(() =>
    readStored(STORAGE_KEYS.accent, ["indigo", "sky", "emerald"] as const, "indigo"),
  );

  useEffect(() => {
    document.documentElement.setAttribute("data-theme", mode);
    try {
      localStorage.setItem(STORAGE_KEYS.mode, mode);
    } catch {
      // ignore
    }
  }, [mode]);

  useEffect(() => {
    document.documentElement.setAttribute("data-density", density);
    try {
      localStorage.setItem(STORAGE_KEYS.density, density);
    } catch {
      // ignore
    }
  }, [density]);

  useEffect(() => {
    document.documentElement.setAttribute("data-accent", accent);
    try {
      localStorage.setItem(STORAGE_KEYS.accent, accent);
    } catch {
      // ignore
    }
  }, [accent]);

  const value = useMemo<ThemeContextValue>(
    () => ({
      mode,
      density,
      accent,
      setMode: setModeState,
      toggleMode: () => setModeState((prev) => (prev === "dark" ? "light" : "dark")),
      setDensity: setDensityState,
      setAccent: setAccentState,
    }),
    [mode, density, accent],
  );

  return <ThemeContext.Provider value={value}>{children}</ThemeContext.Provider>;
}

export function useTheme(): ThemeContextValue {
  const ctx = useContext(ThemeContext);
  if (!ctx) {
    throw new Error("useTheme must be used within ThemeProvider");
  }
  return ctx;
}
