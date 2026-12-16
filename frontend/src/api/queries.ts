/**
 * TanStack Query Server-State Layer + SSE Real-Time Cache Invalidation Bridge.
 *
 * Centralizes all server caching, request cancellation (eliminating rapid-click race conditions),
 * and live SSE -> query invalidation rules so feature views never duplicate backend filter logic.
 */

import { QueryClient, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect } from "react";
import { syncVendorDescriptors } from "../theme/vendors";
import { hubApi, type SessionListParams } from "./client";
import { reportFrontendLog } from "./logger";
import { useRealtimeEvents } from "./realtime";
import type { SessionDetail } from "./types";

export const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      staleTime: 10_000,
      refetchOnWindowFocus: false,
      retry: 1,
    },
  },
});

export const queryKeys = {
  vendors: ["vendors"] as const,
  overview: ["overview"] as const,
  sessionsRoot: ["sessions"] as const,
  sessionLists: ["sessions", "list"] as const,
  sessionList: (params: SessionListParams) => ["sessions", "list", params] as const,
  sessionDetail: (vendor: string, sessionId: string) =>
    ["sessions", "detail", vendor, sessionId] as const,
  memoriesRoot: ["memories"] as const,
  memories: (vendor: string) => ["memories", vendor] as const,
  extensionsRoot: ["extensions"] as const,
  skills: ["extensions", "skills"] as const,
  plugins: ["extensions", "plugins"] as const,
  mcp: ["extensions", "mcp"] as const,
  preferences: ["preferences"] as const,
  systemStatus: ["system", "status"] as const,
  schemaHealth: ["system", "schemaHealth"] as const,
  migrations: ["migrations"] as const,
};

export function useVendorsQuery() {
  const query = useQuery({
    queryKey: queryKeys.vendors,
    queryFn: () => hubApi.listVendors(),
    staleTime: 5 * 60_000,
  });

  useEffect(() => {
    if (query.data) {
      syncVendorDescriptors(query.data);
    }
  }, [query.data]);

  return query;
}

export function useOverviewQuery() {
  return useQuery({
    queryKey: queryKeys.overview,
    queryFn: () => hubApi.getOverview(),
  });
}

export function useSessionsQuery(params: SessionListParams) {
  return useQuery({
    queryKey: queryKeys.sessionList(params),
    queryFn: ({ signal }) => hubApi.listSessions(params, signal),
    placeholderData: (prev) => prev,
  });
}

export function useSessionDetailQuery(
  selectedRef: { vendor: string; id: string } | null,
) {
  return useQuery({
    queryKey: selectedRef
      ? queryKeys.sessionDetail(selectedRef.vendor, selectedRef.id)
      : ["sessions", "detail", "__none__"],
    queryFn: ({ signal }) =>
      hubApi.getSession(selectedRef!.vendor, selectedRef!.id, false, signal),
    enabled: Boolean(selectedRef),
  });
}

export function useMemoriesQuery(vendor: string) {
  return useQuery({
    queryKey: queryKeys.memories(vendor),
    queryFn: () => hubApi.listMemories(vendor),
  });
}

export function useSkillsQuery() {
  return useQuery({
    queryKey: queryKeys.skills,
    queryFn: () => hubApi.listSkills(),
  });
}

export function usePluginsQuery() {
  return useQuery({
    queryKey: queryKeys.plugins,
    queryFn: () => hubApi.listPlugins(),
  });
}

export function useMcpServersQuery() {
  return useQuery({
    queryKey: queryKeys.mcp,
    queryFn: () => hubApi.listMcpServers(),
  });
}

export function usePreferencesQuery() {
  return useQuery({
    queryKey: queryKeys.preferences,
    queryFn: () => hubApi.getPreferences(),
  });
}

export function useSystemStatusQuery() {
  return useQuery({
    queryKey: queryKeys.systemStatus,
    queryFn: () => hubApi.getSystemStatus(),
  });
}

export function useSchemaHealthQuery() {
  return useQuery({
    queryKey: queryKeys.schemaHealth,
    queryFn: () => hubApi.getSchemaHealth(),
  });
}

export function useMigrationsQuery() {
  return useQuery({
    queryKey: queryKeys.migrations,
    queryFn: () => hubApi.listMigrations(),
  });
}

/**
 * Mount once at the root `App` level: translates SSE push events into targeted TanStack Query
 * cache invalidations and snapshot updates.
 */
export function useRealtimeQueryBridge(options?: {
  onJobFinished?: (payload: {
    id: string;
    kind: string;
    status: "succeeded" | "failed";
    result?: unknown;
    error?: string | null;
  }) => void;
}): void {
  const qc = useQueryClient();

  useRealtimeEvents((ev) => {
    try {
      if (ev.type === "connected") {
        return;
      }

      if (ev.type === "reconnected") {
        void qc.invalidateQueries();
        return;
      }

      if (ev.type === "session.upserted") {
        const v = ev.payload.vendor || ev.payload.summary?.vendor;
        const sid = ev.payload.session_id || ev.payload.summary?.id;
        void qc.invalidateQueries({ queryKey: queryKeys.overview });
        void qc.invalidateQueries({ queryKey: queryKeys.sessionLists });
        if (v && sid) {
          void qc.invalidateQueries({ queryKey: queryKeys.sessionDetail(v, sid) });
        }
        return;
      }

      if (ev.type === "session.recycled") {
        const recSummary = ev.payload.summary;
        const v = ev.payload.vendor || recSummary?.vendor;
        const sid = ev.payload.session_id || recSummary?.id;
        void qc.invalidateQueries({ queryKey: queryKeys.overview });
        void qc.invalidateQueries({ queryKey: queryKeys.sessionLists });
        // Keep open session readable on screen with its Recycle Bin snapshot banner
        if (v && sid) {
          qc.setQueryData<SessionDetail | undefined>(
            queryKeys.sessionDetail(v, sid),
            (prev) =>
              prev
                ? {
                    ...prev,
                    is_source_deleted: true,
                    source_deleted_at:
                      recSummary?.source_deleted_at || new Date().toISOString(),
                  }
                : prev,
          );
        }
        return;
      }

      if (ev.type === "session.purged" || ev.type === "recycle_bin.emptied") {
        void qc.invalidateQueries({ queryKey: queryKeys.overview });
        void qc.invalidateQueries({ queryKey: queryKeys.sessionLists });
        return;
      }

      if (ev.type === "index.completed") {
        void qc.invalidateQueries({ queryKey: queryKeys.overview });
        void qc.invalidateQueries({ queryKey: queryKeys.sessionsRoot });
        void qc.invalidateQueries({ queryKey: queryKeys.systemStatus });
        return;
      }

      if (ev.type === "config.changed") {
        void qc.invalidateQueries({ queryKey: queryKeys.overview });
        const cats = ev.payload.categories || [];
        if (cats.includes("memories")) {
          void qc.invalidateQueries({ queryKey: queryKeys.memoriesRoot });
        }
        if (cats.includes("extensions")) {
          void qc.invalidateQueries({ queryKey: queryKeys.extensionsRoot });
        }
        if (cats.includes("preferences")) {
          void qc.invalidateQueries({ queryKey: queryKeys.preferences });
        }
        return;
      }

      if (ev.type === "job.updated") {
        const { id, kind, status, result, error } = ev.payload;
        if (id && kind && (status === "succeeded" || status === "failed")) {
          options?.onJobFinished?.({ id, kind, status, result, error });
        }
      }
    } catch (err: unknown) {
      reportFrontendLog({
        level: "WARNING",
        event: "frontend.realtime_bridge_error",
        message: err instanceof Error ? err.message : String(err),
      });
    }
  });
}
