/**
 * Frontend Trace ID & Global Crash/Rejection Telemetry Bridge.
 * Forwards uncaught JS exceptions, unhandled Promise rejections, and React ErrorBoundary crashes
 * into AgentHub's unified backend structured log (`agenthub.frontend`), with re-entrancy & rate guards.
 */

import { buildApiHeaders, generateClientTraceId } from "./auth";

export { generateClientTraceId };

const API_BASE = (import.meta.env.VITE_API_BASE as string | undefined) || "";

let _reporting = false;
let _installed = false;
let _recentCount = 0;
let _windowStart = Date.now();

export function reportFrontendLog(payload: {
  level?: "INFO" | "WARNING" | "ERROR";
  event: string;
  message: string;
  stack?: string;
  context?: Record<string, unknown>;
}): void {
  if (_reporting) return;
  const now = Date.now();
  if (now - _windowStart > 10_000) {
    _windowStart = now;
    _recentCount = 0;
  }
  if (_recentCount >= 15) return;
  _recentCount += 1;

  _reporting = true;
  fetch(`${API_BASE}/api/system/logs/client`, {
    method: "POST",
    headers: buildApiHeaders(),
    body: JSON.stringify({
      level: payload.level || "ERROR",
      event: payload.event,
      message: payload.message,
      stack: payload.stack || "",
      context: {
        url: typeof window !== "undefined" ? window.location.href : "",
        ...(payload.context || {}),
      },
    }),
  })
    .catch(() => {
      // Never throw when backend is offline or restarting
    })
    .finally(() => {
      _reporting = false;
    });
}

export function installGlobalErrorHandlers(): void {
  if (_installed) return;
  _installed = true;

  window.addEventListener("error", (ev: ErrorEvent) => {
    reportFrontendLog({
      level: "ERROR",
      event: "frontend.window_error",
      message: ev.message || "Uncaught window error",
      stack: ev.error?.stack || `${ev.filename || ""}:${ev.lineno || 0}:${ev.colno || 0}`,
    });
  });

  window.addEventListener("unhandledrejection", (ev: PromiseRejectionEvent) => {
    const reason = ev.reason;
    const msg = reason instanceof Error ? reason.message : String(reason || "Unhandled promise rejection");
    if (msg.includes("[trace:")) return;
    reportFrontendLog({
      level: "ERROR",
      event: "frontend.unhandled_rejection",
      message: msg,
      stack: reason instanceof Error ? reason.stack || "" : "",
    });
  });
}
