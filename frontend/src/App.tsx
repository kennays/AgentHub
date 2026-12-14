import { useCallback, useEffect, useRef, useState } from "react";
import { hubApi } from "./api/client";
import { useRealtimeEvents } from "./api/realtime";
import type { OverviewStats } from "./api/types";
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

export function App() {
  const { t, fmt } = useI18n();
  const toast = useToast();

  const [tab, setTab] = useState<TabId>("sessions");
  const [visitedTabs, setVisitedTabs] = useState<Set<TabId>>(() => new Set(["sessions"]));
  const [overview, setOverview] = useState<OverviewStats | null>(null);
  const [reindexing, setReindexing] = useState<boolean>(false);
  const [refreshTrigger, setRefreshTrigger] = useState<number>(0);

  const handleSelectTab = useCallback((next: TabId) => {
    setTab(next);
    setVisitedTabs((prev) => {
      if (prev.has(next)) return prev;
      const copy = new Set(prev);
      copy.add(next);
      return copy;
    });
  }, []);

  const loadOverview = useCallback(() => {
    hubApi
      .getOverview()
      .then(setOverview)
      .catch(() => {});
  }, []);

  useEffect(() => {
    loadOverview();
    const timer = window.setTimeout(loadOverview, 2000);
    return () => window.clearTimeout(timer);
  }, [loadOverview]);

  const overviewDebounceRef = useRef<number | null>(null);
  useRealtimeEvents((ev) => {
    if (ev.type === "connected") return;
    if (overviewDebounceRef.current !== null) {
      window.clearTimeout(overviewDebounceRef.current);
    }
    overviewDebounceRef.current = window.setTimeout(() => {
      overviewDebounceRef.current = null;
      loadOverview();
    }, 350);
  });

  const handleReindex = async () => {
    setReindexing(true);
    try {
      const res = await hubApi.reindex();
      toast.success(
        fmt(t.app.actions.reindexDone, {
          codex: res.indexed.codex ?? 0,
          claude: res.indexed.claude ?? 0,
          antigravity: res.indexed.antigravity ?? 0,
        }),
      );
      loadOverview();
      setRefreshTrigger((n) => n + 1);
    } catch (e: unknown) {
      toast.error(fmt(t.app.actions.reindexFailed, { error: (e as Error).message }));
    } finally {
      setReindexing(false);
    }
  };

  return (
    <div className="ah-workbench">
      <div className="ah-workbench-body">
        <ActivityBar
          activeTab={tab}
          onSelectTab={handleSelectTab}
          reindexing={reindexing}
          onReindex={handleReindex}
        />

        {visitedTabs.has("sessions") && (
          <section className={`ah-view-panel ${tab !== "sessions" ? "is-hidden" : ""}`}>
            <SessionsView
              projects={overview?.projects || []}
              recycleBinCount={overview?.recycle_bin_count || 0}
              refreshTrigger={refreshTrigger}
              onMigrated={() => {
                loadOverview();
                setRefreshTrigger((n) => n + 1);
              }}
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
