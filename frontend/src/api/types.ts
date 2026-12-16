/**
 * TypeScript API Contracts derived directly from FastAPI's generated OpenAPI schema (`./generated`).
 *
 * `StripIndex<T>` removes the `[key: string]: unknown` index signature emitted for `FlexibleIRModel`
 * (`extra="allow"`) so TypeScript preserves strict named-property checking while staying 100% coupled
 * to the generated backend OpenAPI schema.
 */

import type { components } from "./generated";

type Schemas = components["schemas"];

type StripIndex<T> = {
  [K in keyof T as string extends K
    ? never
    : number extends K
      ? never
      : symbol extends K
        ? never
        : K]: T[K];
};

type CleanSchema<
  Name extends keyof Schemas,
  Req extends keyof StripIndex<Schemas[Name]> = never,
> = Omit<StripIndex<Schemas[Name]>, Req> & Required<Pick<StripIndex<Schemas[Name]>, Req>>;

/** Open vendor identifier (e.g. "codex", "claude", "antigravity", "cursor"). */
export type Vendor = string;
export type TargetSurface = Schemas["TargetSurface"];
export type EventKind = Schemas["EventKind"];

export type VendorDescriptor = CleanSchema<"VendorDescriptor", "surfaces">;
export type MediaBlock = CleanSchema<"MediaBlock"> & {
  extra_fields?: Record<string, unknown>;
};
export type CanonicalToolInput = CleanSchema<"CanonicalToolInput", "missing_fields">;
export type IREvent = Omit<
  CleanSchema<"IREvent", "compaction_meta" | "provenance" | "extra_fields">,
  "media"
> & {
  media: MediaBlock[];
};
export type TokenUsage = CleanSchema<"TokenUsage">;
export type SessionSummary = CleanSchema<"IRSessionSummary">;
export type SessionDetail = Omit<
  CleanSchema<"IRSession", "token_usage" | "subagent_ids" | "artifacts">,
  "events"
> & {
  events: IREvent[];
};

export type OverviewStats = CleanSchema<"OverviewStatsResponse">;
export type ReindexResponse = CleanSchema<"ReindexResponse", "moved_to_recycle_bin">;
export type PurgeStats = CleanSchema<"PurgeStatsResponse">;
export type JobInfo = CleanSchema<"JobInfo">;

export type MigrationRequest = CleanSchema<"MigrationRequest">;
export type MigrationResult = CleanSchema<"MigrationResult", "warnings"> & {
  created_at?: string;
  device_id?: string;
};
export type MigrationHistoryEntry = CleanSchema<"MigrationHistoryEntry", "warnings">;

export type MemoryItem = CleanSchema<"IRMemoryItem">;
export type SkillItem = CleanSchema<"IRSkill", "supporting_files">;
export type PluginItem = CleanSchema<"IRPlugin", "capabilities">;
export type McpServerItem = CleanSchema<"IRMcpServer", "args" | "env_keys" | "header_keys">;
export type VendorPreferences = CleanSchema<"IRVendorPreferences", "raw_settings">;

export type SchemaDriftNotice = CleanSchema<"SchemaDriftNoticeResponse", "sample_keys">;
export type SchemaHealth = CleanSchema<"SchemaHealthResponse">;
export type PathMapping = CleanSchema<"PathMappingItem">;
export type SystemStatus = CleanSchema<"SystemStatusResponse">;

export type LogLevel = "DEBUG" | "INFO" | "WARNING" | "ERROR";
export type LogFileMeta = CleanSchema<"LogFileMetaResponse">;
export type LogStats = Omit<CleanSchema<"LogStatsResponse">, "level"> & { level: LogLevel };
export type LogEntry = CleanSchema<"LogEntryResponse", "context">;
export type LogQueryResponse = {
  stats: LogStats;
  entries: LogEntry[];
};

export type RealtimeEventType =
  | "connected"
  | "reconnected"
  | "session.upserted"
  | "session.recycled"
  | "session.purged"
  | "recycle_bin.emptied"
  | "index.completed"
  | "config.changed"
  | "job.updated";

export interface RealtimeEventEnvelope {
  seq: number;
  type: RealtimeEventType;
  timestamp?: string;
  payload: {
    vendor?: Vendor;
    session_id?: string;
    summary?: SessionSummary;
    categories?: Array<"memories" | "extensions" | "preferences">;
    counts?: Record<string, number>;
    moved_to_recycle_bin?: Record<string, number>;
    purged_sessions?: number;
    watching?: boolean;
    watched_roots?: string[];
    id?: string;
    kind?: string;
    status?: JobInfo["status"];
    result?: unknown;
    error?: string | null;
  };
}
