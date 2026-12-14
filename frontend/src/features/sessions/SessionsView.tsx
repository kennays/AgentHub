import { useCallback, useEffect, useRef, useState } from "react";
import { Loader2, MessageSquare } from "lucide-react";
import { hubApi } from "../../api/client";
import { useRealtimeEvents } from "../../api/realtime";
import type { SessionDetail, SessionSummary } from "../../api/types";
import { EmptyState, useConfirm, useToast } from "../../components/ui";
import { useI18n } from "../../i18n/I18nProvider";
import { MigrateModal } from "./MigrateModal";
import { SessionHeader } from "./SessionHeader";
import { SessionSidebar } from "./SessionSidebar";
import { SessionTimeline } from "./SessionTimeline";

export function SessionsView({
  projects,
  recycleBinCount = 0,
  refreshTrigger,
  onMigrated,
}: {
  projects: string[];
  recycleBinCount?: number;
  refreshTrigger: number;
  onMigrated: () => void;
}) {
  const { t, fmt } = useI18n();
  const toast = useToast();
  const confirm = useConfirm();

  const [vendor, setVendor] = useState<string>("all");
  const [project, setProject] = useState<string>("");
  const [query, setQuery] = useState<string>("");
  const [includeSubagents, setIncludeSubagents] = useState<boolean>(false);
  const [scope, setScope] = useState<"active" | "recycle_bin">("active");

  const [sessions, setSessions] = useState<SessionSummary[]>([]);
  const [selected, setSelected] = useState<SessionDetail | null>(null);
  const [loadingDetail, setLoadingDetail] = useState<boolean>(false);

  const [showThinking, setShowThinking] = useState<boolean>(true);
  const [showTools, setShowTools] = useState<boolean>(true);
  const [migOpen, setMigOpen] = useState<boolean>(false);

  const matchesActiveFilters = useCallback(
    (item: SessionSummary): boolean => {
      if (scope === "recycle_bin") {
        if (!item.is_source_deleted) return false;
      } else if (item.is_source_deleted) {
        return false;
      }
      if (vendor !== "all" && item.vendor !== vendor) return false;
      if (project && item.project_name !== project) return false;
      if (scope !== "recycle_bin" && !includeSubagents && item.is_subagent) return false;
      return true;
    },
    [vendor, project, includeSubagents, scope],
  );

  const sortSessionRows = useCallback(
    (rows: SessionSummary[]): SessionSummary[] => {
      const copy = [...rows];
      if (scope === "recycle_bin") {
        copy.sort((a, b) =>
          String(b.source_deleted_at || b.updated_at || "").localeCompare(
            String(a.source_deleted_at || a.updated_at || ""),
          ),
        );
      } else {
        copy.sort((a, b) =>
          String(b.updated_at || b.created_at || "").localeCompare(
            String(a.updated_at || a.created_at || ""),
          ),
        );
      }
      return copy;
    },
    [scope],
  );

  const fetchListSilently = useCallback(() => {
    hubApi
      .listSessions({ vendor, project, q: query, include_subagents: includeSubagents, scope })
      .then((rows) => {
        setSessions(rows);
      })
      .catch(() => {});
  }, [vendor, project, query, includeSubagents, scope]);

  const refreshSelectedSilently = useCallback((v: SessionSummary["vendor"], sid: string) => {
    hubApi
      .getSession(v, sid)
      .then((detail) => {
        setSelected((prev) => (prev && prev.vendor === v && prev.id === sid ? detail : prev));
      })
      .catch(() => {});
  }, []);

  useEffect(() => {
    const runFetch = () => {
      hubApi
        .listSessions({ vendor, project, q: query, include_subagents: includeSubagents, scope })
        .then((rows) => {
          setSessions(rows);
        })
        .catch((err: Error) =>
          toast.error(fmt(t.sessions.loadListFailed, { error: err.message })),
        );
    };

    if (!query.trim()) {
      runFetch();
      return;
    }
    const timer = window.setTimeout(runFetch, 150);
    return () => window.clearTimeout(timer);
  }, [vendor, project, query, includeSubagents, scope, refreshTrigger]);

  const searchSyncTimerRef = useRef<number | null>(null);
  useRealtimeEvents((ev) => {
    if (ev.type === "session.upserted") {
      const upSummary = ev.payload.summary;
      const evVendor = (ev.payload.vendor || upSummary?.vendor) as SessionSummary["vendor"] | undefined;
      const evSid = ev.payload.session_id || upSummary?.id;

      if (query.trim()) {
        if (searchSyncTimerRef.current !== null) window.clearTimeout(searchSyncTimerRef.current);
        searchSyncTimerRef.current = window.setTimeout(fetchListSilently, 280);
      } else if (upSummary) {
        setSessions((prev) => {
          const without = prev.filter((r) => !(r.vendor === upSummary.vendor && r.id === upSummary.id));
          if (!matchesActiveFilters(upSummary)) {
            return without;
          }
          return sortSessionRows([upSummary, ...without]);
        });
      } else {
        fetchListSilently();
      }

      if (selected && evVendor && evSid && selected.vendor === evVendor && selected.id === evSid) {
        refreshSelectedSilently(evVendor, evSid);
      }
      return;
    }

    if (ev.type === "session.recycled") {
      const recSummary = ev.payload.summary;
      const evVendor = (ev.payload.vendor || recSummary?.vendor) as SessionSummary["vendor"] | undefined;
      const evSid = ev.payload.session_id || recSummary?.id;
      if (!evVendor || !evSid) return;

      setSessions((prev) => {
        const without = prev.filter((r) => !(r.vendor === evVendor && r.id === evSid));
        if (recSummary && matchesActiveFilters(recSummary)) {
          return sortSessionRows([recSummary, ...without]);
        }
        return without;
      });

      // Keep open session readable on screen with its Recycle Bin snapshot banner instead of blanking out!
      if (selected && selected.vendor === evVendor && selected.id === evSid) {
        setSelected((prev) =>
          prev
            ? {
                ...prev,
                is_source_deleted: true,
                source_deleted_at: recSummary?.source_deleted_at || new Date().toISOString(),
              }
            : prev,
        );
      }
      return;
    }

    if (ev.type === "session.purged") {
      const evVendor = ev.payload.vendor;
      const evSid = ev.payload.session_id;
      setSessions((prev) => prev.filter((r) => !(r.vendor === evVendor && r.id === evSid)));
      if (selected && selected.vendor === evVendor && selected.id === evSid) {
        setSelected(null);
      }
      return;
    }

    if (ev.type === "recycle_bin.emptied") {
      if (scope === "recycle_bin") {
        fetchListSilently();
      }
      if (selected?.is_source_deleted) {
        const targetV = ev.payload.vendor;
        if (!targetV || targetV === "all" || targetV === selected.vendor) {
          setSelected(null);
        }
      }
      return;
    }

    if (ev.type === "index.completed" || ev.type === "reconnected") {
      fetchListSilently();
      if (selected) {
        refreshSelectedSilently(selected.vendor, selected.id);
      }
    }
  });

  const handlePurgeCurrentSession = async () => {
    if (!selected) return;
    const ok = await confirm({
      title: t.sessions.recycleBin.purgeConfirmTitle,
      description: fmt(t.sessions.recycleBin.purgeConfirmDesc, { title: selected.title }),
      confirmText: t.sessions.recycleBin.purgeBtn,
      danger: true,
    });
    if (!ok) return;
    try {
      const res = await hubApi.purgeSession(selected.vendor, selected.id);
      toast.success(fmt(t.sessions.recycleBin.purgedToast, { media: res.reclaimed_media_assets }));
      setSelected(null);
      onMigrated();
    } catch (e: unknown) {
      toast.error((e as Error).message);
    }
  };

  const handleEmptyRecycleBin = async () => {
    const ok = await confirm({
      title: t.sessions.recycleBin.emptyConfirmTitle,
      description: t.sessions.recycleBin.emptyConfirmDesc,
      confirmText: t.sessions.recycleBin.emptyBtn,
      danger: true,
    });
    if (!ok) return;
    try {
      const targetVendor = vendor !== "all" ? (vendor as "codex" | "claude" | "antigravity") : undefined;
      const res = await hubApi.emptyRecycleBin(targetVendor);
      toast.success(
        fmt(t.sessions.recycleBin.emptiedToast, {
          count: res.purged_sessions,
          media: res.reclaimed_media_assets,
        }),
      );
      setSelected(null);
      onMigrated();
    } catch (e: unknown) {
      toast.error((e as Error).message);
    }
  };

  const handleSelectSession = async (s: SessionSummary) => {
    setLoadingDetail(true);
    try {
      const detail = await hubApi.getSession(s.vendor, s.id);
      setSelected(detail);
    } catch (e: unknown) {
      toast.error(fmt(t.sessions.loadDetailFailed, { error: (e as Error).message }));
    } finally {
      setLoadingDetail(false);
    }
  };

  return (
    <>
      <SessionSidebar
        vendor={vendor}
        onVendorChange={setVendor}
        project={project}
        onProjectChange={setProject}
        projects={projects}
        query={query}
        onQueryChange={setQuery}
        includeSubagents={includeSubagents}
        onIncludeSubagentsChange={setIncludeSubagents}
        scope={scope}
        onScopeChange={setScope}
        recycleBinCount={recycleBinCount}
        onEmptyRecycleBin={handleEmptyRecycleBin}
        sessions={sessions}
        selectedKey={selected ? `${selected.vendor}:${selected.id}` : null}
        onSelectSession={handleSelectSession}
      />

      <main className="ah-canvas">
        {!selected && !loadingDetail && (
          <EmptyState
            icon={<MessageSquare size={20} />}
            title={t.sessions.emptySelectTitle}
            description={t.sessions.emptySelectDesc}
          />
        )}

        {loadingDetail && (
          <div className="ui-empty">
            <Loader2 size={22} className="spin" color="var(--accent)" />
            <div className="ui-empty-desc">{t.sessions.loadingDetail}</div>
          </div>
        )}

        {selected && !loadingDetail && (
          <>
            <SessionHeader
              session={selected}
              showThinking={showThinking}
              onToggleThinking={() => setShowThinking((v) => !v)}
              showTools={showTools}
              onToggleTools={() => setShowTools((v) => !v)}
              onOpenMigrate={() => setMigOpen(true)}
              onPurgeSession={handlePurgeCurrentSession}
            />
            <SessionTimeline
              sessionKey={`${selected.vendor}:${selected.id}`}
              events={selected.events}
              showThinking={showThinking}
              showTools={showTools}
            />
          </>
        )}
      </main>

      <MigrateModal
        open={migOpen}
        session={selected}
        onClose={() => setMigOpen(false)}
        onMigrated={() => {
          onMigrated();
        }}
      />
    </>
  );
}
