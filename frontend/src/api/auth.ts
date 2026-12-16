/**
 * Runtime API authentication & request tracing header builder.
 *
 * - In embedded desktop / production mode (`GET /`), FastAPI injects `<meta name="agenthub-token">`.
 * - In separated Vite dev mode, Vite's `/api` proxy injects `X-AgentHub-Token` automatically
 *   (or `VITE_API_TOKEN` can be supplied for remote gateway mode).
 */

export const TOKEN_HEADER = "X-AgentHub-Token";

let cachedDomToken: string | null = null;

export function generateClientTraceId(): string {
  const rand = Math.random().toString(16).slice(2, 10);
  const ts = (Date.now() & 0xffff).toString(16).padStart(4, "0");
  return `fe_${ts}${rand}`;
}

export function getClientApiToken(): string {
  const envTok = (import.meta.env.VITE_API_TOKEN as string | undefined)?.trim();
  if (envTok) {
    return envTok;
  }
  if (cachedDomToken !== null) {
    return cachedDomToken;
  }
  if (typeof document !== "undefined") {
    const meta = document.querySelector('meta[name="agenthub-token"]');
    const content = meta?.getAttribute("content")?.trim() || "";
    cachedDomToken = content;
    return content;
  }
  return "";
}

export function buildApiHeaders(extra?: HeadersInit, traceId?: string): Record<string, string> {
  const headers: Record<string, string> = {
    "Content-Type": "application/json",
    "X-Request-ID": traceId || generateClientTraceId(),
  };
  const token = getClientApiToken();
  if (token) {
    headers[TOKEN_HEADER] = token;
  }
  if (extra) {
    const normalized = new Headers(extra);
    normalized.forEach((value, key) => {
      headers[key] = value;
    });
  }
  return headers;
}
