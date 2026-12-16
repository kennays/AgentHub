import { useQueryClient } from "@tanstack/react-query";
import { Loader2, MessageSquare } from "lucide-react";
import { useEffect, useState } from "react";
import { hubApi } from "../../api/client";
import {
  queryKeys,
  useSessionDetailQuery,
  useSessionsQuery,
} from "../../api/queries";
import { useRealtimeEvents } from "../../api/realtime";
import type { SessionSummary } from "../../api/types";
import { EmptyState, useConfirm, useToast } from "../../components/ui";
import { useI18n } from "../../i18n/I18nProvider";
import { MigrateModal } from "./MigrateModal";
import { SessionHeader } from "./SessionHeader";
import { SessionSidebar } from "./SessionSidebar";
import { SessionTimeline } from "./SessionTimeline";

export function SessionsView({
  projects,
  recycleBinCount = 0,
}: {
  projects: string[];
  recycleBinCount?: number;
}) {
  const { t, fmt } = useI18n();
  const toast = useToast();
  const confirm = useConfirm();
  const qc = useQueryClient();

  const [vendor, setVendor] = useState<string>("all");
  const [project, setProject] = useState<string>("");
  const [query, setQuery] = useState<string>("");
  const [debouncedQuery, setDebouncedQuery] = useState<string>("");
  const [includeSubagents, setIncludeSubagents] = useState<boolean>(false);
  const [scope, setScope] = useState<"active" | "recycle_bin">("active");

  const [selectedRef, setSelectedRef] = useState<{ vendor: string; id: string } | null>(null);
  const [showThinking, setShowThinking] = useState<boolean>(true);
  const [showTools, setShowTools] = useState<boolean>(true);
  const [migOpen, setMigOpen] = useState<boolean>(false);

  useEffect(() => {
    const timer = window.setTimeout(() => setDebouncedQuery(query), 150);
    return () => window.clearTimeout(timer);
  }, [query]);

  const sessionsQuery = useSessionsQuery({
    vendor,
    project,
    q: debouncedQuery,
    include_subagents: includeSubagents,
    scope,
  });

  const detailQuery = useSessionDetailQuery(selectedRef);
  const sessions = sessionsQuery.data || [];
  const selected = detailQuery.data || null;
  const loadingDetail = Boolean(selectedRef) && detailQuery.isPending;

  useEffect(() => {
    if (sessionsQuery.error) {
      toast.error(fmt(t.sessions.loadListFailed, { error: (sessionsQuery.error as Error).message }));
    }
  }, [sessionsQuery.error, fmt, t.sessions.loadListFailed, toast]);

  useEffect(() => {
    if (detailQuery.error) {
      toast.error(fmt(t.sessions.loadDetailFailed, { error: (detailQuery.error as Error).message }));
    }
  }, [detailQuery.error, fmt, t.sessions.loadDetailFailed, toast]);

  // Clear selection only if the open session was permanently purged
  useRealtimeEvents((ev) => {
    if (
      ev.type === "session.purged" &&
      selectedRef &&
      ev.payload.vendor === selectedRef.vendor &&
      ev.payload.session_id === selectedRef.id
    ) {
      setSelectedRef(null);
      return;
    }
    if (ev.type === "recycle_bin.emptied" && selected?.is_source_deleted) {
      const targetV = ev.payload.vendor;
      if (!targetV || targetV === "all" || targetV === selected.vendor) {
        setSelectedRef(null);
      }
    }
  });

  const invalidateAfterMutation = () => {
    void qc.invalidateQueries({ queryKey: queryKeys.overview });
    void qc.invalidateQueries({ queryKey: queryKeys.sessionLists });
    void qc.invalidateQueries({ queryKey: queryKeys.migrations });
  };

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
      qc.removeQueries({ queryKey: queryKeys.sessionDetail(selected.vendor, selected.id) });
      setSelectedRef(null);
      invalidateAfterMutation();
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
      const targetVendor = vendor !== "all" ? vendor : undefined;
      const res = await hubApi.emptyRecycleBin(targetVendor);
      toast.success(
        fmt(t.sessions.recycleBin.emptiedToast, {
          count: res.purged_sessions,
          media: res.reclaimed_media_assets,
        }),
      );
      if (selected?.is_source_deleted) {
        setSelectedRef(null);
      }
      invalidateAfterMutation();
    } catch (e: unknown) {
      toast.error((e as Error).message);
    }
  };

  const handleSelectSession = (s: SessionSummary) => {
    setSelectedRef({ vendor: s.vendor, id: s.id });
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
        selectedKey={selectedRef ? `${selectedRef.vendor}:${selectedRef.id}` : null}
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
        onMigrated={invalidateAfterMutation}
      />
    </>
  );
}
