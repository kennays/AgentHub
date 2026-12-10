import {
  ArrowRightLeft,
  Brain,
  Coins,
  Cpu,
  Database,
  Download,
  FileJson,
  Folder,
  GitBranch,
  Wrench,
} from "lucide-react";
import { hubApi } from "../../api/client";
import type { SessionDetail } from "../../api/types";
import { Button, LinkButton, VendorBadge } from "../../components/ui";
import { useI18n } from "../../i18n/I18nProvider";

export function SessionHeader({
  session,
  showThinking,
  onToggleThinking,
  showTools,
  onToggleTools,
  onOpenMigrate,
}: {
  session: SessionDetail;
  showThinking: boolean;
  onToggleThinking: () => void;
  showTools: boolean;
  onToggleTools: () => void;
  onOpenMigrate: () => void;
}) {
  const { t, fmt, normalizeProjectLabel } = useI18n();

  return (
    <header className="ah-canvas-header">
      <div className="ah-canvas-header-main">
        <div className="ah-canvas-title-row">
          <VendorBadge vendor={session.vendor} />
          <span className="ah-canvas-title" title={session.title}>
            {session.title}
          </span>
        </div>

        <div className="ah-canvas-subtitle tabular-nums">
          <span className="ah-meta-chip">
            <Folder size={11.5} />
            <span>{normalizeProjectLabel(session.project_path)}</span>
          </span>
          {session.git_branch && (
            <span className="ah-meta-chip">
              <GitBranch size={11.5} />
              <code>{session.git_branch}</code>
            </span>
          )}
          {session.model && (
            <span className="ah-meta-chip">
              <Cpu size={11.5} />
              <span>{session.model}</span>
            </span>
          )}
          {session.storage_channel && (
            <span className="ah-meta-chip">
              <Database size={11.5} />
              <span>{fmt(t.sessions.header.storageChannel, { channel: session.storage_channel })}</span>
            </span>
          )}
          {session.token_usage.input_tokens > 0 && (
            <span className="ah-meta-chip">
              <Coins size={11.5} />
              <span>
                {fmt(t.sessions.header.tokens, {
                  input: session.token_usage.input_tokens.toLocaleString(),
                  output: session.token_usage.output_tokens.toLocaleString(),
                })}
              </span>
            </span>
          )}
          {session.token_usage.total_cost_usd != null && (
            <span className="ah-meta-chip">
              <span>{fmt(t.sessions.header.cost, { cost: session.token_usage.total_cost_usd })}</span>
            </span>
          )}
        </div>
      </div>

      <div className="ah-canvas-actions tabular-nums">
        <Button
          size="sm"
          variant={showThinking ? "active-soft" : "secondary"}
          icon={<Brain size={12.5} />}
          onClick={onToggleThinking}
        >
          {showThinking ? t.sessions.header.hideThinking : t.sessions.header.showThinking} ({session.thinking_count})
        </Button>

        <Button
          size="sm"
          variant={showTools ? "active-soft" : "secondary"}
          icon={<Wrench size={12.5} />}
          onClick={onToggleTools}
        >
          {showTools ? t.sessions.header.hideTools : t.sessions.header.showTools} ({session.tool_call_count})
        </Button>

        <LinkButton
          size="sm"
          icon={<Download size={12.5} />}
          href={hubApi.exportUrl(session.vendor, session.id, "md")}
          target="_blank"
          rel="noreferrer"
        >
          {t.sessions.header.exportMd}
        </LinkButton>

        <LinkButton
          size="sm"
          icon={<FileJson size={12.5} />}
          href={hubApi.exportUrl(session.vendor, session.id, "json")}
          target="_blank"
          rel="noreferrer"
        >
          {t.sessions.header.exportJson}
        </LinkButton>

        <LinkButton
          size="sm"
          icon={<Download size={12.5} />}
          href={hubApi.exportUrl(session.vendor, session.id, "zip")}
          target="_blank"
          rel="noreferrer"
        >
          {t.sessions.header.exportZip}
        </LinkButton>

        <Button
          size="md"
          variant="primary"
          icon={<ArrowRightLeft size={13} />}
          onClick={onOpenMigrate}
        >
          {t.sessions.header.migrateBtn}
        </Button>
      </div>
    </header>
  );
}
