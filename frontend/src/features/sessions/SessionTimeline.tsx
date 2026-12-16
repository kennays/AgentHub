import { memo, useEffect, useMemo, useRef, useState } from "react";
import {
  ArrowDown,
  Bot,
  Brain,
  ChevronRight,
  ImageOff,
  Minimize2,
  Settings2,
  Sparkles,
  Terminal,
  User,
  Wrench,
} from "lucide-react";
import { hubApi } from "../../api/client";
import type { IREvent, MediaBlock } from "../../api/types";
import { MarkdownRenderer } from "../../components/MarkdownRenderer";
import { Badge } from "../../components/ui";
import { useI18n } from "../../i18n/I18nProvider";

const INITIAL_RENDER_BATCH = 80;
const PROGRESSIVE_BATCH_STEP = 140;

function resolveMediaSrc(m: MediaBlock): string {
  if (m.asset_id) return hubApi.mediaAssetUrl(m.asset_id);
  if (m.data_url) return m.data_url;
  if (m.remote_url) return m.remote_url;
  if (m.extra_fields?.missing_on_disk) return "";
  return m.local_path ? hubApi.localMediaUrl(m.local_path) : "";
}

const TimelineItemRow = memo(function TimelineItemRow({
  ev,
  pairedResult,
  showThinking,
  showTools,
}: {
  ev: IREvent;
  pairedResult?: IREvent;
  showThinking: boolean;
  showTools: boolean;
}) {
  const { t, fmt, formatShortTime } = useI18n();

  const renderMediaList = (media: MediaBlock[]) => {
    if (!media || media.length === 0) return null;
    return (
      <div className="ah-media-list">
        {media.map((m, idx) => {
          const src = resolveMediaSrc(m);
          if (src) {
            return (
              <img
                key={idx}
                className="ah-media-img"
                src={src}
                alt={m.filename || "media"}
                loading="lazy"
              />
            );
          }
          if (m.extra_fields?.missing_on_disk) {
            return (
              <div key={idx} className="ah-media-missing">
                <ImageOff size={12.5} />
                <span>
                  {fmt(t.sessions.timeline.missingMedia, {
                    name: m.filename || m.local_path || "image",
                  })}
                </span>
              </div>
            );
          }
          return null;
        })}
      </div>
    );
  };

  if (ev.kind === "compaction") {
    return (
      <div className="ah-compaction-divider">
        <div className="ah-compaction-head">
          <span style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
            <Minimize2 size={13.5} />
            <span>{t.sessions.timeline.compactionTitle}</span>
          </span>
          <span className="tabular-nums">{formatShortTime(ev.timestamp)}</span>
        </div>
        {ev.text && (
          <div style={{ fontSize: "var(--text-xs)", color: "var(--text-secondary)", whiteSpace: "pre-wrap" }}>
            {ev.text}
          </div>
        )}
      </div>
    );
  }

  if (ev.kind === "thinking") {
    if (!showThinking || !ev.text) return null;
    return (
      <details className="ah-step-fold">
        <summary className="ah-step-summary">
          <ChevronRight size={13} className="ah-step-chevron" />
          <Brain size={13} color="var(--accent)" />
          <span style={{ fontWeight: 500 }}>{t.sessions.timeline.thinkingTitle}</span>
          <Badge tone="neutral" className="tabular-nums">
            {fmt(t.sessions.timeline.charCount, { count: ev.text.length })}
          </Badge>
        </summary>
        <div className="ah-step-body">
          <pre className="ah-step-pre">{ev.text}</pre>
        </div>
      </details>
    );
  }

  if (ev.kind === "tool_call") {
    if (!showTools) return null;
    const inputText =
      typeof ev.tool_input === "object" && ev.tool_input !== null
        ? JSON.stringify(ev.tool_input, null, 2)
        : String(ev.tool_input || "");
    const isErr = ev.is_error || pairedResult?.is_error;

    return (
      <details className="ah-step-fold">
        <summary className="ah-step-summary">
          <ChevronRight size={13} className="ah-step-chevron" />
          <Terminal size={13} color="var(--text-secondary)" />
          <code style={{ fontWeight: 600, color: "var(--text-primary)" }}>{ev.tool_name}</code>
          {ev.canonical_tool && <Badge tone="neutral">{ev.canonical_tool}</Badge>}
          <span style={{ marginLeft: "auto" }}>
            <Badge tone={isErr ? "danger" : "success"}>
              {isErr ? t.common.error : t.common.ok}
            </Badge>
          </span>
        </summary>
        <div className="ah-step-body">
          <div className="ah-step-section">
            <div className="ah-step-section-head">
              <span>{t.sessions.timeline.toolInput}</span>
            </div>
            <pre className="ah-step-pre">{inputText || "{}"}</pre>
          </div>

          {pairedResult && (
            <div
              className="ah-step-section"
              style={{ borderTop: "1px solid var(--border-subtle)", paddingTop: 10 }}
            >
              <div className="ah-step-section-head">
                <span>{t.sessions.timeline.toolOutput}</span>
              </div>
              <pre className="ah-step-pre">
                {pairedResult.text || t.sessions.timeline.toolEmpty}
              </pre>
              {renderMediaList(pairedResult.media)}
            </div>
          )}
        </div>
      </details>
    );
  }

  if (ev.kind === "tool_result") {
    if (!showTools) return null;
    return (
      <details className="ah-step-fold">
        <summary className="ah-step-summary">
          <ChevronRight size={13} className="ah-step-chevron" />
          <Wrench size={13} />
          <span>
            {fmt(t.sessions.timeline.toolResultOnly, {
              name: ev.tool_name || ev.tool_call_id || "tool",
            })}
          </span>
        </summary>
        <div className="ah-step-body">
          <pre className="ah-step-pre">{ev.text || t.sessions.timeline.toolEmpty}</pre>
          {renderMediaList(ev.media)}
        </div>
      </details>
    );
  }

  if (ev.kind === "extension") {
    return (
      <details className="ah-step-fold">
        <summary className="ah-step-summary">
          <ChevronRight size={13} className="ah-step-chevron" />
          <Sparkles size={13} color="var(--accent)" />
          <Badge tone="accent">{t.sessions.timeline.extensionBadge}</Badge>
          <span style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
            {ev.text?.slice(0, 80)}
          </span>
        </summary>
        <div className="ah-step-body">
          <pre className="ah-step-pre">{JSON.stringify(ev.extra_fields, null, 2)}</pre>
        </div>
      </details>
    );
  }

  const isUser = ev.role === "user";
  const isSystem = ev.role === "system";
  const roleLabel = isUser
    ? t.sessions.timeline.user
    : ev.role === "assistant"
      ? t.sessions.timeline.assistant
      : t.sessions.timeline.system;

  return (
    <article className={`ah-turn-card ${isUser ? "ah-turn-user" : isSystem ? "ah-turn-system" : ""}`}>
      <div className="ah-turn-head">
        <span className="ah-role-pill">
          <span className="ah-role-icon">
            {isUser ? <User size={12} /> : isSystem ? <Settings2 size={12} /> : <Bot size={12} />}
          </span>
          <span>{roleLabel}</span>
        </span>
        <span className="tabular-nums">{formatShortTime(ev.timestamp)}</span>
      </div>

      {renderMediaList(ev.media)}
      <MarkdownRenderer content={ev.text || ""} />
    </article>
  );
});

export function SessionTimeline({
  sessionKey,
  events,
  showThinking,
  showTools,
}: {
  sessionKey: string;
  events: IREvent[];
  showThinking: boolean;
  showTools: boolean;
}) {
  const { t, fmt } = useI18n();
  const scrollRef = useRef<HTMLDivElement | null>(null);
  const isNearBottomRef = useRef<boolean>(true);
  const prevKeyRef = useRef<string>("");
  const prevSigRef = useRef<{ count: number; tailLen: number }>({ count: 0, tailLen: 0 });
  const [unreadCount, setUnreadCount] = useState<number>(0);

  const timelineItems = useMemo(() => {
    const resMap = new Map<string, { ev: IREvent; idx: number }>();
    const consumed = new Set<number>();
    events.forEach((ev, idx) => {
      if (ev.kind === "tool_result" && ev.tool_call_id && !resMap.has(ev.tool_call_id)) {
        resMap.set(ev.tool_call_id, { ev, idx });
      }
    });
    const out: Array<{ ev: IREvent; pairedResult?: IREvent }> = [];
    events.forEach((ev, idx) => {
      if (consumed.has(idx)) return;
      if (ev.kind === "tool_call" && ev.tool_call_id && resMap.has(ev.tool_call_id)) {
        const pair = resMap.get(ev.tool_call_id)!;
        consumed.add(pair.idx);
        out.push({ ev, pairedResult: pair.ev });
      } else {
        out.push({ ev });
      }
    });
    return out;
  }, [events]);

  const [renderedCount, setRenderedCount] = useState<number>(() =>
    Math.min(timelineItems.length, INITIAL_RENDER_BATCH),
  );
  const activeKeyRef = useRef<string>(sessionKey);

  // Time-sliced progressive mounting so 2,000+ event conversations paint frame 1 instantly (<20ms)
  useEffect(() => {
    if (activeKeyRef.current !== sessionKey) {
      activeKeyRef.current = sessionKey;
      setRenderedCount(Math.min(timelineItems.length, INITIAL_RENDER_BATCH));
    }
  }, [sessionKey, timelineItems.length]);

  useEffect(() => {
    if (renderedCount >= timelineItems.length) return;
    const timer = window.setTimeout(() => {
      setRenderedCount((cur) => Math.min(timelineItems.length, cur + PROGRESSIVE_BATCH_STEP));
    }, 20);
    return () => window.clearTimeout(timer);
  }, [renderedCount, timelineItems.length]);

  const handleScroll = () => {
    const el = scrollRef.current;
    if (!el) return;
    const dist = el.scrollHeight - el.scrollTop - el.clientHeight;
    const near = dist <= 108;
    isNearBottomRef.current = near;
    if (near && unreadCount > 0) {
      setUnreadCount(0);
    }
  };

  const scrollToLatest = () => {
    setRenderedCount(timelineItems.length);
    window.requestAnimationFrame(() => {
      const el = scrollRef.current;
      if (!el) return;
      el.scrollTo({ top: el.scrollHeight, behavior: "smooth" });
      isNearBottomRef.current = true;
      setUnreadCount(0);
    });
  };

  useEffect(() => {
    const tailLen = events.length > 0 ? (events[events.length - 1].text?.length || 0) : 0;
    if (prevKeyRef.current !== sessionKey) {
      prevKeyRef.current = sessionKey;
      prevSigRef.current = { count: events.length, tailLen };
      setUnreadCount(0);
      if (scrollRef.current) {
        scrollRef.current.scrollTop = 0;
      }
      isNearBottomRef.current = timelineItems.length <= 12;
      return;
    }

    const grew =
      events.length > prevSigRef.current.count ||
      (events.length === prevSigRef.current.count && tailLen > prevSigRef.current.tailLen);

    if (grew) {
      const addedCount = Math.max(1, events.length - prevSigRef.current.count);
      prevSigRef.current = { count: events.length, tailLen };
      if (isNearBottomRef.current) {
        setRenderedCount(timelineItems.length);
        window.requestAnimationFrame(() => {
          const el = scrollRef.current;
          if (el) {
            el.scrollTo({ top: el.scrollHeight, behavior: "smooth" });
          }
        });
      } else {
        setUnreadCount((c) => c + addedCount);
      }
    } else {
      prevSigRef.current = { count: events.length, tailLen };
    }
  }, [sessionKey, events, timelineItems.length]);

  const visibleItems =
    renderedCount >= timelineItems.length ? timelineItems : timelineItems.slice(0, renderedCount);

  return (
    <div style={{ position: "relative", flex: 1, display: "flex", flexDirection: "column", minHeight: 0 }}>
      <div ref={scrollRef} onScroll={handleScroll} className="ah-canvas-scroll">
        <div className="ah-timeline">
          {visibleItems.map(({ ev, pairedResult }) => (
            <TimelineItemRow
              key={ev.index}
              ev={ev}
              pairedResult={pairedResult}
              showThinking={showThinking}
              showTools={showTools}
            />
          ))}
        </div>
      </div>

      {unreadCount > 0 && (
        <button
          type="button"
          onClick={scrollToLatest}
          style={{
            position: "absolute",
            right: 24,
            bottom: 20,
            zIndex: 20,
            display: "inline-flex",
            alignItems: "center",
            gap: 6,
            padding: "7px 14px",
            borderRadius: 999,
            border: "1px solid var(--accent)",
            background: "var(--accent)",
            color: "#ffffff",
            fontSize: "var(--text-xs)",
            fontWeight: 600,
            cursor: "pointer",
            boxShadow: "0 6px 18px rgba(0, 0, 0, 0.28)",
          }}
        >
          <ArrowDown size={13} />
          <span>{fmt(t.sessions.timeline.newMessagesBtn, { count: unreadCount })}</span>
        </button>
      )}
    </div>
  );
}
