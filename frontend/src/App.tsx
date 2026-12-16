import { useQueryClient } from "@tanstack/react-query";
import { useCallback, useState } from "react";
import { hubApi } from "./api/client";
import {
  queryKeys,
  useOverviewQuery,
  useRealtimeQueryBridge,
  useVendorsQuery,
} from "./api/queries";
import { useToast } from "./components/ui";
import { ExtensionsView } from "./features/extensions/ExtensionsView";
import { ActivityBar } from "./features/layout/ActivityBar";
import type { TabId } from "./features/layout/navigation";
import { StatusBar } from "./features/layout/StatusBar";
import { LogsView } from "./features/logs/LogsView";
import { MemoriesView } from "./features/memories/MemoriesView";
import { PreferencesView } from "./features/preferences/PreferencesView";
import { SessionsView } from "./features/sessions/SessionsView";
import { SystemView } from "./features/system/SystemView";
import { useI18n } from "./i18n/I18nProvider";
import { getVendorMeta } from "./theme/vendors";

function formatIndexedCounts(indexed: Record<string, number>): string {
  return Object.entries(indexed)
    .map(([v, count]) => `${getVendorMeta(v).shortName} ${count}`)
    .join(" · ");
}

export function App() {
  const { t, fmt } = useI18n();
  const toast = useToast();
  const qc = useQueryClient();

  const [tab, setTab] = useState<TabId>("sessions");
  const [visitedTabs, setVisitedTabs] = useState<Set<TabId>>(() => new Set(["sessions"]));
  const [activeReindexJobId, setActiveReindexJobId] = useState<string | null>(null);

  useVendorsQuery();
  const { data: overview = null } = useOverviewQuery();

  useRealtimeQueryBridge({
    onJobFinished: ({ id, status, result, error }) => {
      if (id !== activeReindexJobId) return;
      setActiveReindexJobId(null);
      if (status === "succeeded") {
        const indexed = (result as { indexed?: Record<string, number> } | undefined)?.indexed || {};
        toast.success(fmt(t.app.actions.reindexDone, { summary: formatIndexedCounts(indexed) }));
        void qc.invalidateQueries({ queryKey: queryKeys.overview });
        void qc.invalidateQueries({ queryKey: queryKeys.sessionsRoot });
      } else {
        toast.error(fmt(t.app.actions.reindexFailed, { error: error || "Job failed" }));
      }
    },
  });

  const handleSelectTab = useCallback((next: TabId) => {
    setTab(next);
    setVisitedTabs((prev) => {
      if (prev.has(next)) return prev;
      const copy = new Set(prev);
      copy.add(next);
      return copy;
    });
  }, []);

  const handleReindex = async () => {
    if (activeReindexJobId) return;
    try {
      const job = await hubApi.startReindexJob();
      if (job.status === "succeeded") {
        const indexed = (job.result as { indexed?: Record<string, number> } | undefined)?.indexed || {};
        toast.success(fmt(t.app.actions.reindexDone, { summary: formatIndexedCounts(indexed) }));
        void qc.invalidateQueries({ queryKey: queryKeys.overview });
        void qc.invalidateQueries({ queryKey: queryKeys.sessionsRoot });
        return;
      }
      setActiveReindexJobId(job.id);
    } catch (e: unknown) {
      setActiveReindexJobId(null);
      toast.error(fmt(t.app.actions.reindexFailed, { error: (e as Error).message }));
    }
  };

  return (
    <div className="ah-workbench">
      <div className="ah-workbench-body">
        <ActivityBar
          activeTab={tab}
          onSelectTab={handleSelectTab}
          reindexing={Boolean(activeReindexJobId)}
          onReindex={handleReindex}
        />

        {visitedTabs.has("sessions") && (
          <section className={`ah-view-panel ${tab !== "sessions" ? "is-hidden" : ""}`}>
            <SessionsView
              projects={overview?.projects || []}
              recycleBinCount={overview?.recycle_bin_count || 0}
            />
          </section>
        )}

        {visitedTabs.has("memories") && (
          <section className={`ah-view-panel ${tab !== "memories" ? "is-hidden" : ""}`}>
            <MemoriesView />
          </section>
        )}

        {visitedTabs.has("extensions") && (
          <section className={`ah-view-panel ${tab !== "extensions" ? "is-hidden" : ""}`}>
            <ExtensionsView />
          </section>
        )}

        {visitedTabs.has("preferences") && (
          <section className={`ah-view-panel ${tab !== "preferences" ? "is-hidden" : ""}`}>
            <PreferencesView />
          </section>
        )}

        {visitedTabs.has("system") && (
          <section className={`ah-view-panel ${tab !== "system" ? "is-hidden" : ""}`}>
            <SystemView />
          </section>
        )}

        {visitedTabs.has("logs") && (
          <section className={`ah-view-panel ${tab !== "logs" ? "is-hidden" : ""}`}>
            <LogsView active={tab === "logs"} />
          </section>
        )}
      </div>

      <StatusBar overview={overview} onSelectTab={handleSelectTab} />
    </div>
  );
}
