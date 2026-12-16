/**
 * UI-agnostic HTTP Client SDK for AgentHub Backend.
 * Attaches `X-Request-ID` + `X-AgentHub-Token` automatically via `./auth`.
 */

import { buildApiHeaders, generateClientTraceId } from "./auth";
import type {
  JobInfo,
  LogLevel,
  LogQueryResponse,
  LogStats,
  McpServerItem,
  MemoryItem,
  MigrationHistoryEntry,
  MigrationRequest,
  MigrationResult,
  OverviewStats,
  PathMapping,
  PluginItem,
  PurgeStats,
  ReindexResponse,
  SchemaDriftNotice,
  SessionDetail,
  SessionSummary,
  SkillItem,
  SystemStatus,
  Vendor,
  VendorDescriptor,
  VendorPreferences,
} from "./types";

const API_BASE = (import.meta.env.VITE_API_BASE as string | undefined) || "";

async function requestJson<T>(path: string, init?: RequestInit): Promise<T> {
  const reqTraceId = generateClientTraceId();
  const res = await fetch(`${API_BASE}${path}`, {
    ...init,
    headers: buildApiHeaders(init?.headers, reqTraceId),
  });
  const echoedTrace = res.headers.get("X-Request-ID") || reqTraceId;
  if (!res.ok) {
    let detail = `${res.status} ${res.statusText}`;
    try {
      const body = (await res.json()) as { detail?: string };
      detail = body.detail || JSON.stringify(body);
    } catch {
      // ignore non-JSON error body
    }
    throw new Error(`${detail} [trace:${echoedTrace}]`);
  }
  return res.json() as Promise<T>;
}

export interface SessionListParams {
  vendor?: string;
  project?: string;
  q?: string;
  include_subagents?: boolean;
  scope?: "active" | "recycle_bin" | "all";
}

export const hubApi = {
  listVendors: () => requestJson<VendorDescriptor[]>("/api/vendors"),

  getOverview: () => requestJson<OverviewStats>("/api/overview"),

  reindex: (vendor?: Vendor, force = false) => {
    const sp = new URLSearchParams();
    if (vendor) sp.set("vendor", vendor);
    if (force) sp.set("force", "true");
    const qs = sp.toString();
    return requestJson<ReindexResponse>(`/api/reindex${qs ? `?${qs}` : ""}`, { method: "POST" });
  },

  startReindexJob: (vendor?: Vendor, force = false) => {
    const sp = new URLSearchParams();
    if (vendor) sp.set("vendor", vendor);
    if (force) sp.set("force", "true");
    const qs = sp.toString();
    return requestJson<JobInfo>(`/api/jobs/reindex${qs ? `?${qs}` : ""}`, { method: "POST" });
  },

  getJob: (jobId: string) => requestJson<JobInfo>(`/api/jobs/${encodeURIComponent(jobId)}`),

  listSessions: (params: SessionListParams, signal?: AbortSignal) => {
    const sp = new URLSearchParams();
    if (params.vendor && params.vendor !== "all") sp.set("vendor", params.vendor);
    if (params.project) sp.set("project", params.project);
    if (params.q) sp.set("q", params.q);
    if (params.include_subagents) sp.set("include_subagents", "true");
    if (params.scope && params.scope !== "active") sp.set("scope", params.scope);
    return requestJson<SessionSummary[]>(`/api/sessions?${sp.toString()}`, { signal });
  },

  getSession: (vendor: Vendor, sessionId: string, refresh = false, signal?: AbortSignal) =>
    requestJson<SessionDetail>(
      `/api/sessions/${encodeURIComponent(vendor)}/${encodeURIComponent(sessionId)}${refresh ? "?refresh=true" : ""}`,
      { signal },
    ),

  eventsStreamUrl: () => `${API_BASE}/api/events/stream`,

  purgeSession: (vendor: Vendor, sessionId: string) =>
    requestJson<PurgeStats>(
      `/api/sessions/${encodeURIComponent(vendor)}/${encodeURIComponent(sessionId)}`,
      { method: "DELETE" },
    ),

  emptyRecycleBin: (vendor?: Vendor) =>
    requestJson<PurgeStats>(
      `/api/recycle-bin${vendor ? `?vendor=${encodeURIComponent(vendor)}` : ""}`,
      { method: "DELETE" },
    ),

  exportUrl: (vendor: Vendor, sessionId: string, fmt: "md" | "json" | "zip") =>
    `${API_BASE}/api/sessions/${encodeURIComponent(vendor)}/${encodeURIComponent(sessionId)}/export?fmt=${fmt}`,

  mediaAssetUrl: (assetId: string) => `${API_BASE}/api/media/${encodeURIComponent(assetId)}`,

  localMediaUrl: (localPath: string) => `${API_BASE}/api/local-media?path=${encodeURIComponent(localPath)}`,

  migrateSession: (req: MigrationRequest) =>
    requestJson<MigrationResult>("/api/migrate", {
      method: "POST",
      body: JSON.stringify(req),
    }),

  listMigrations: () => requestJson<MigrationHistoryEntry[]>("/api/migrations"),

  listMemories: (vendor?: string) =>
    requestJson<MemoryItem[]>(
      vendor && vendor !== "all" ? `/api/memories?vendor=${encodeURIComponent(vendor)}` : "/api/memories",
    ),

  saveMemory: (vendor: Vendor, file_path: string, content: string) =>
    requestJson<MemoryItem>("/api/memories", {
      method: "POST",
      body: JSON.stringify({ vendor, file_path, content }),
    }),

  deleteMemory: (vendor: Vendor, file_path: string) =>
    requestJson<{ ok: boolean }>(
      `/api/memories?vendor=${encodeURIComponent(vendor)}&file_path=${encodeURIComponent(file_path)}`,
      { method: "DELETE" },
    ),

  listSkills: () => requestJson<SkillItem[]>("/api/skills"),

  distributeSkill: (name: string, content: string, target_vendors: Vendor[]) =>
    requestJson<SkillItem[]>("/api/skills", {
      method: "POST",
      body: JSON.stringify({ name, content, target_vendors }),
    }),

  deleteSkill: (vendor: Vendor, skill_md_path: string) =>
    requestJson<{ ok: boolean }>(
      `/api/skills?vendor=${encodeURIComponent(vendor)}&skill_md_path=${encodeURIComponent(skill_md_path)}`,
      { method: "DELETE" },
    ),

  listPlugins: () => requestJson<PluginItem[]>("/api/plugins"),

  togglePlugin: (vendor: Vendor, plugin_name: string, enabled: boolean) =>
    requestJson<{ ok: boolean }>("/api/plugins/toggle", {
      method: "POST",
      body: JSON.stringify({ vendor, plugin_name, enabled }),
    }),

  listMcpServers: () => requestJson<McpServerItem[]>("/api/mcp"),

  distributeMcpServer: (name: string, config: Record<string, unknown>, target_vendors: Vendor[]) =>
    requestJson<McpServerItem[]>("/api/mcp", {
      method: "POST",
      body: JSON.stringify({ name, config, target_vendors }),
    }),

  deleteMcpServer: (vendor: Vendor, name: string) =>
    requestJson<{ ok: boolean }>(
      `/api/mcp?vendor=${encodeURIComponent(vendor)}&name=${encodeURIComponent(name)}`,
      { method: "DELETE" },
    ),

  getPreferences: () => requestJson<Record<Vendor, VendorPreferences>>("/api/preferences"),

  updateVendorPreferences: (vendor: Vendor, updates: Record<string, unknown>) =>
    requestJson<VendorPreferences>(`/api/preferences/${encodeURIComponent(vendor)}`, {
      method: "POST",
      body: JSON.stringify({ updates }),
    }),

  broadcastInstructions: (content: string, target_vendors: Vendor[]) =>
    requestJson<Record<string, VendorPreferences>>("/api/preferences-broadcast-instructions", {
      method: "POST",
      body: JSON.stringify({ content, target_vendors }),
    }),

  getSystemStatus: () => requestJson<SystemStatus>("/api/system/status"),

  getSchemaHealth: () =>
    requestJson<{ drift_count: number; forward_compat_mode: string; notices: SchemaDriftNotice[] }>(
      "/api/system/schema-health",
    ),

  reloadToolSpecs: () =>
    requestJson<{ ok: boolean }>("/api/system/reload-tool-specs", {
      method: "POST",
    }),

  savePathMappings: (mappings: Array<{ label: string; remote_prefix: string; local_prefix: string }>) =>
    requestJson<PathMapping[]>("/api/system/path-mappings", {
      method: "POST",
      body: JSON.stringify(mappings),
    }),

  getLogs: (params: {
    level?: string;
    logger_prefix?: string;
    vendor?: string;
    q?: string;
    trace_id?: string;
    limit?: number;
    source?: "memory" | "file";
  }) => {
    const sp = new URLSearchParams();
    if (params.level && params.level !== "ALL") sp.set("level", params.level);
    if (params.logger_prefix) sp.set("logger_prefix", params.logger_prefix);
    if (params.vendor && params.vendor !== "all") sp.set("vendor", params.vendor);
    if (params.q) sp.set("q", params.q);
    if (params.trace_id) sp.set("trace_id", params.trace_id);
    if (params.limit) sp.set("limit", String(params.limit));
    if (params.source) sp.set("source", params.source);
    return requestJson<LogQueryResponse>(`/api/system/logs?${sp.toString()}`);
  },

  setLogLevel: (level: LogLevel) =>
    requestJson<{ ok: boolean; level: string; stats: LogStats }>("/api/system/logs/level", {
      method: "POST",
      body: JSON.stringify({ level }),
    }),

  clearLogs: () =>
    requestJson<{ ok: boolean; stats: LogStats }>("/api/system/logs/clear", {
      method: "POST",
    }),

  diagnosticExportUrl: () => `${API_BASE}/api/system/logs/export`,
};
