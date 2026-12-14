/**
 * Decoupled TypeScript API Contracts between Frontend UI and FastAPI Backend.
 * Swapping or rewriting the UI layer never requires changing these API types.
 */

export type Vendor = "codex" | "claude" | "antigravity";
export type TargetSurface = "both" | "desktop" | "cli";

export type EventKind =
  | "message"
  | "thinking"
  | "tool_call"
  | "tool_result"
  | "compaction"
  | "subagent"
  | "system"
  | "extension";

export interface MediaBlock {
  asset_id?: string | null;
  media_type: string;
  size_bytes?: number;
  data_url?: string | null;
  remote_url?: string | null;
  local_path?: string | null;
  filename?: string | null;
  extra_fields?: Record<string, unknown>;
}

export interface CanonicalToolInput {
  tool_kind: string;
  valid: boolean;
  missing_fields: string[];
  command?: string | null;
  cwd?: string | null;
  description?: string | null;
  timeout_ms?: number | null;
  path?: string | null;
  start_line?: number | null;
  line_count?: number | null;
  content?: string | null;
  op_kind?: string | null;
  hunks?: Array<{ old_string: string; new_string: string }>;
  pattern?: string | null;
  include_globs?: string[];
  case_insensitive?: boolean | null;
  query?: string | null;
  domains?: string[];
  url?: string | null;
  prompt?: string | null;
  agent_type?: string | null;
  role?: string | null;
  recipient?: string | null;
  message?: string | null;
  plan_steps?: Array<{ title: string; status: string }>;
  explanation?: string | null;
  questions?: Array<{
    id: string;
    header: string;
    question: string;
    multi_select: boolean;
    options: Array<{ label: string; description: string }>;
  }>;
  skill_name?: string | null;
  skill_args?: unknown;
  extra_args?: Record<string, unknown>;
}

export interface IREvent {
  index: number;
  kind: EventKind;
  role: "user" | "assistant" | "system" | "tool";
  timestamp?: string | null;
  text?: string | null;
  tool_name?: string | null;
  canonical_tool?: string | null;
  canonical_input?: CanonicalToolInput | null;
  tool_call_id?: string | null;
  tool_input?: Record<string, unknown> | string | null;
  is_error: boolean;
  media: MediaBlock[];
  compaction_meta: Record<string, unknown>;
  provenance: Record<string, unknown>;
  extra_fields: Record<string, unknown>;
}

export interface TokenUsage {
  input_tokens: number;
  output_tokens: number;
  cache_read_tokens: number;
  cache_write_tokens: number;
  total_cost_usd?: number | null;
}

export interface SessionSummary {
  id: string;
  vendor: Vendor;
  title: string;
  project_path: string;
  project_name: string;
  git_branch: string;
  model: string;
  created_at?: string | null;
  updated_at?: string | null;
  event_count: number;
  message_count: number;
  tool_call_count: number;
  thinking_count: number;
  compaction_count: number;
  extension_count: number;
  has_media: boolean;
  is_subagent: boolean;
  is_archived?: boolean;
  is_source_deleted?: boolean;
  source_deleted_at?: string | null;
  parent_session_id?: string | null;
  source_path: string;
  storage_channel: string;
  snippet: string;
  device_id: string;
  sync_revision: number;
  content_hash: string;
}

export interface SessionDetail extends SessionSummary {
  cli_version: string;
  token_usage: TokenUsage;
  subagent_ids: string[];
  artifacts: string[];
  events: IREvent[];
}

export interface OverviewStats {
  total_sessions: number;
  sessions_by_vendor: Record<string, number>;
  recycle_bin_count?: number;
  projects: string[];
  memories_count: number;
  skills_count: number;
  plugins_count: number;
  mcp_count: number;
}

export interface PurgeStats {
  ok: boolean;
  purged_sessions: number;
  reclaimed_media_assets: number;
  reclaimed_media_bytes: number;
  recycle_bin_count: number;
}

export interface MigrationRequest {
  source_vendor: Vendor;
  source_session_id: string;
  target_vendor: Vendor;
  target_surface?: TargetSurface;
  target_cwd?: string | null;
  preserve_thinking: boolean;
  translate_tools: boolean;
  custom_title?: string | null;
}

export interface MigrationResult {
  source_vendor: Vendor;
  source_session_id: string;
  target_vendor: Vendor;
  target_surface?: TargetSurface;
  synced_surfaces?: string[];
  target_session_id: string;
  target_path: string;
  resume_command: string;
  events_migrated: number;
  thinking_blocks_migrated: number;
  tool_calls_translated: number;
  media_migrated?: number;
  external_outputs_relocated?: number;
  compaction_applied: boolean;
  warnings: string[];
  created_at?: string;
  device_id?: string;
}

export interface MemoryItem {
  id: string;
  vendor: Vendor;
  scope: string;
  project_path: string;
  title: string;
  file_path: string;
  content: string;
  updated_at?: string | null;
  size_bytes: number;
  writable: boolean;
}

export interface SkillItem {
  id: string;
  name: string;
  vendor: Vendor;
  scope: string;
  description: string;
  dir_path: string;
  skill_md_path: string;
  content: string;
  supporting_files: string[];
  enabled: boolean;
  writable: boolean;
}

export interface PluginItem {
  id: string;
  name: string;
  vendor: Vendor;
  display_name: string;
  version: string;
  description: string;
  enabled: boolean;
  path: string;
  capabilities: string[];
}

export interface McpServerItem {
  id: string;
  name: string;
  vendor: Vendor;
  scope: string;
  transport: string;
  command?: string | null;
  args: string[];
  url?: string | null;
  cwd?: string | null;
  env_keys: string[];
  header_keys: string[];
  enabled: boolean;
  source_path: string;
}

export interface VendorPreferences {
  vendor: Vendor;
  config_path: string;
  instructions_path: string;
  instructions_content: string;
  model: string;
  reasoning_effort: string;
  theme: string;
  auto_compact?: boolean | null;
  sandbox_mode: string;
  approval_policy: string;
  raw_settings: Record<string, unknown>;
}

export interface SchemaDriftNotice {
  vendor: string;
  component: string;
  kind: string;
  identifier: string;
  sample_keys: string[];
  source_hint: string;
  count: number;
  first_seen_at: string;
}

export interface SystemStatus {
  os: string;
  python_executable: string;
  python_version: string;
  device_id: string;
  account: {
    authenticated: boolean;
    tier: string;
    device_id: string;
    os_name: string;
    enabled_cloud_features: string[];
  };
  cloud_sync_connected: boolean;
  registered_vendors: string[];
  detected_paths: Record<string, string>;
  realtime?: {
    watching: boolean;
    watched_roots: string[];
    event_seq: number;
  };
  path_mappings: Array<{ id?: number; label: string; remote_prefix: string; local_prefix: string }>;
  recent_commands: Array<{ command_id: string; action: string; origin: string; requested_at: string; status: string }>;
  logging?: LogStats;
}

export type LogLevel = "DEBUG" | "INFO" | "WARNING" | "ERROR";

export interface LogFileMeta {
  name: string;
  path: string;
  size_bytes: number;
  updated_at: string;
}

export interface LogStats {
  level: LogLevel;
  log_dir: string;
  counts: Record<string, number>;
  files: LogFileMeta[];
}

export interface LogEntry {
  seq?: number;
  timestamp: string;
  level: string;
  logger: string;
  event: string;
  message: string;
  trace_id: string;
  vendor: string;
  surface: string;
  duration_ms?: number | null;
  module: string;
  context: Record<string, unknown>;
  exception?: string | null;
}

export interface LogQueryResponse {
  stats: LogStats;
  entries: LogEntry[];
}

export type RealtimeEventType =
  | "connected"
  | "reconnected"
  | "session.upserted"
  | "session.recycled"
  | "session.purged"
  | "recycle_bin.emptied"
  | "index.completed"
  | "config.changed";

export interface RealtimeEventEnvelope {
  seq: number;
  type: RealtimeEventType;
  timestamp?: string;
  payload: {
    vendor?: Vendor | string;
    session_id?: string;
    summary?: SessionSummary;
    categories?: Array<"memories" | "extensions" | "preferences">;
    counts?: Record<string, number>;
    moved_to_recycle_bin?: Record<string, number>;
    purged_sessions?: number;
    watching?: boolean;
    watched_roots?: string[];
  };
}
