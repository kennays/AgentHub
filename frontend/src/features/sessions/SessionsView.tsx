import { useEffect, useState } from "react";
import { Loader2, MessageSquare } from "lucide-react";
import { hubApi } from "../../api/client";
import type { SessionDetail, SessionSummary } from "../../api/types";
import { EmptyState, useToast } from "../../components/ui";
import { useI18n } from "../../i18n/I18nProvider";
import { MigrateModal } from "./MigrateModal";
import { SessionHeader } from "./SessionHeader";
import { SessionSidebar } from "./SessionSidebar";
import { SessionTimeline } from "./SessionTimeline";

export function SessionsView({
  projects,
  refreshTrigger,
  onMigrated,
}: {
  projects: string[];
  refreshTrigger: number;
  onMigrated: () => void;
}) {
  const { t, fmt } = useI18n();
  const toast = useToast();

  const [vendor, setVendor] = useState<string>("all");
  const [project, setProject] = useState<string>("");
  const [query, setQuery] = useState<string>("");
  const [includeSubagents, setIncludeSubagents] = useState<boolean>(false);

  const [sessions, setSessions] = useState<SessionSummary[]>([]);
  const [selected, setSelected] = useState<SessionDetail | null>(null);
  const [loadingDetail, setLoadingDetail] = useState<boolean>(false);

  const [showThinking, setShowThinking] = useState<boolean>(true);
  const [showTools, setShowTools] = useState<boolean>(true);
  const [migOpen, setMigOpen] = useState<boolean>(false);

  useEffect(() => {
    const timer = window.setTimeout(() => {
      hubApi
        .listSessions({ vendor, project, q: query, include_subagents: includeSubagents })
        .then(setSessions)
        .catch((err: Error) =>
          toast.error(fmt(t.sessions.loadListFailed, { error: err.message })),
        );
    }, 150);
    return () => window.clearTimeout(timer);
  }, [vendor, project, query, includeSubagents, refreshTrigger]);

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
            />
            <SessionTimeline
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
