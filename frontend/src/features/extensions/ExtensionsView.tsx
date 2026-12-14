import { useEffect, useState } from "react";
import { Blocks, Lock, Plug, Plus, Server, Share2, Shield, Sparkles, Trash2 } from "lucide-react";
import { hubApi } from "../../api/client";
import { useRealtimeEvents } from "../../api/realtime";
import type { McpServerItem, PluginItem, SkillItem } from "../../api/types";
import {
  Badge,
  Button,
  EmptyState,
  SegmentedControl,
  Switch,
  useConfirm,
  useToast,
  VendorBadge,
} from "../../components/ui";
import { useI18n } from "../../i18n/I18nProvider";
import { getVendorMeta } from "../../theme/vendors";
import { McpDistributeModal } from "./McpDistributeModal";
import { SkillDistributeModal } from "./SkillDistributeModal";

type ExtensionTab = "skills" | "plugins" | "mcp";

export function ExtensionsView() {
  const { t, fmt } = useI18n();
  const toast = useToast();
  const confirm = useConfirm();

  const [tab, setTab] = useState<ExtensionTab>("skills");
  const [skills, setSkills] = useState<SkillItem[]>([]);
  const [plugins, setPlugins] = useState<PluginItem[]>([]);
  const [mcps, setMcps] = useState<McpServerItem[]>([]);

  // Skill Modal State
  const [skillModalOpen, setSkillModalOpen] = useState(false);
  const [editingSkillName, setEditingSkillName] = useState("");
  const [editingSkillContent, setEditingSkillContent] = useState("");

  // MCP Modal State
  const [mcpModalOpen, setMcpModalOpen] = useState(false);

  const reloadAll = async () => {
    try {
      const [skList, plList, mcpList] = await Promise.all([
        hubApi.listSkills(),
        hubApi.listPlugins(),
        hubApi.listMcpServers(),
      ]);
      setSkills(skList);
      setPlugins(plList);
      setMcps(mcpList);
    } catch (e: unknown) {
      toast.error((e as Error).message);
    }
  };

  useEffect(() => {
    reloadAll();
  }, []);

  useRealtimeEvents((ev) => {
    if (
      ev.type === "reconnected" ||
      (ev.type === "config.changed" && ev.payload.categories?.includes("extensions"))
    ) {
      reloadAll();
    }
  });

  const handleDeleteSkill = async (sk: SkillItem) => {
    const ok = await confirm({
      title: t.extensions.deleteSkillTitle,
      description: fmt(t.extensions.deleteSkillDesc, {
        vendor: getVendorMeta(sk.vendor).name,
        name: sk.name,
      }),
      danger: true,
    });
    if (!ok) return;
    try {
      await hubApi.deleteSkill(sk.vendor, sk.skill_md_path);
      toast.success(t.extensions.skillDeletedToast);
      reloadAll();
    } catch (e: unknown) {
      toast.error((e as Error).message);
    }
  };

  const handleTogglePlugin = async (p: PluginItem, nextEnabled: boolean) => {
    try {
      await hubApi.togglePlugin(p.vendor, p.name, nextEnabled);
      toast.success(
        fmt(t.extensions.pluginToggledToast, {
          name: p.display_name || p.name,
          state: nextEnabled ? t.common.enabled : t.common.disabled,
        }),
      );
      reloadAll();
    } catch (e: unknown) {
      toast.error((e as Error).message);
    }
  };

  const handleDeleteMcp = async (m: McpServerItem) => {
    const ok = await confirm({
      title: t.extensions.deleteMcpTitle,
      description: fmt(t.extensions.deleteMcpDesc, {
        vendor: getVendorMeta(m.vendor).name,
        name: m.name,
      }),
      danger: true,
    });
    if (!ok) return;
    try {
      await hubApi.deleteMcpServer(m.vendor, m.name);
      toast.success(t.extensions.mcpDeletedToast);
      reloadAll();
    } catch (e: unknown) {
      toast.error((e as Error).message);
    }
  };

  return (
    <main className="ah-canvas">
      <header className="ah-canvas-header">
        <SegmentedControl<ExtensionTab>
          value={tab}
          onChange={setTab}
          options={[
            {
              value: "skills",
              label: t.extensions.tabs.skills,
              count: skills.length,
              icon: <Sparkles size={12.5} />,
            },
            {
              value: "plugins",
              label: t.extensions.tabs.plugins,
              count: plugins.length,
              icon: <Plug size={12.5} />,
            },
            {
              value: "mcp",
              label: t.extensions.tabs.mcp,
              count: mcps.length,
              icon: <Server size={12.5} />,
            },
          ]}
        />

        <div className="ah-canvas-actions">
          {tab === "skills" && (
            <Button
              variant="primary"
              icon={<Plus size={13} />}
              onClick={() => {
                setEditingSkillName("");
                setEditingSkillContent("");
                setSkillModalOpen(true);
              }}
            >
              {t.extensions.newSkillBtn}
            </Button>
          )}
          {tab === "mcp" && (
            <Button variant="primary" icon={<Plus size={13} />} onClick={() => setMcpModalOpen(true)}>
              {t.extensions.newMcpBtn}
            </Button>
          )}
        </div>
      </header>

      <div className="ah-canvas-scroll">
        <div className="ah-stack">
          {/* 1. Skills Grid */}
          {tab === "skills" &&
            (skills.length === 0 ? (
              <EmptyState icon={<Blocks size={20} />} title={t.extensions.emptySkills} />
            ) : (
              <div className="ah-card-grid">
                {skills.map((sk) => (
                  <div key={sk.id} className="ui-card ui-card-interactive">
                    <div className="ui-card-header">
                      <VendorBadge vendor={sk.vendor} />
                      <div style={{ display: "inline-flex", gap: 5 }}>
                        {!sk.writable && (
                          <Badge tone="warning">
                            <Lock size={10} />
                            <span>{t.common.readOnly}</span>
                          </Badge>
                        )}
                        <Badge tone="neutral">{sk.scope}</Badge>
                      </div>
                    </div>

                    <div className="ui-card-title">
                      <Sparkles size={14} color="var(--accent)" />
                      <span>{sk.name}</span>
                    </div>

                    <div className="ui-card-desc" style={{ flex: 1 }}>
                      {sk.description || t.extensions.noDescription}
                    </div>

                    {sk.supporting_files.length > 0 && (
                      <div>
                        <Badge tone="neutral">
                          {fmt(t.extensions.supportingFiles, { count: sk.supporting_files.length })}
                        </Badge>
                      </div>
                    )}

                    <code
                      style={{
                        fontSize: 11,
                        color: "var(--text-tertiary)",
                        wordBreak: "break-all",
                      }}
                    >
                      {sk.skill_md_path}
                    </code>

                    <div style={{ display: "flex", gap: 8, paddingTop: 4 }}>
                      <Button
                        size="sm"
                        icon={<Share2 size={12} />}
                        onClick={() => {
                          setEditingSkillName(sk.name);
                          setEditingSkillContent(sk.content);
                          setSkillModalOpen(true);
                        }}
                      >
                        {t.extensions.editDistributeBtn}
                      </Button>
                      {sk.writable && (
                        <Button
                          size="sm"
                          variant="danger"
                          icon={<Trash2 size={12} />}
                          onClick={() => handleDeleteSkill(sk)}
                        />
                      )}
                    </div>
                  </div>
                ))}
              </div>
            ))}

          {/* 2. Plugins Matrix */}
          {tab === "plugins" &&
            (plugins.length === 0 ? (
              <EmptyState icon={<Plug size={20} />} title={t.extensions.emptyPlugins} />
            ) : (
              <div className="ah-card-grid">
                {plugins.map((p) => (
                  <div key={p.id} className="ui-card ui-card-interactive">
                    <div className="ui-card-header">
                      <div style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
                        <VendorBadge vendor={p.vendor} />
                        {p.version && <Badge tone="neutral" mono>v{p.version}</Badge>}
                      </div>
                      <Switch
                        checked={p.enabled}
                        onChange={(next) => handleTogglePlugin(p, next)}
                        label={p.enabled ? t.common.enabled : t.common.disabled}
                      />
                    </div>

                    <div className="ui-card-title">
                      <Plug size={14} color="var(--accent)" />
                      <span>{p.display_name || p.name}</span>
                    </div>

                    <div className="ui-card-desc" style={{ flex: 1 }}>
                      {p.description || t.extensions.noDescription}
                    </div>

                    {p.capabilities.length > 0 && (
                      <div style={{ fontSize: 11.5, color: "var(--accent)" }}>
                        {fmt(t.extensions.capabilitiesLabel, {
                          list: p.capabilities.join(" · "),
                        })}
                      </div>
                    )}
                  </div>
                ))}
              </div>
            ))}

          {/* 3. MCP Servers Registry */}
          {tab === "mcp" &&
            (mcps.length === 0 ? (
              <EmptyState icon={<Server size={20} />} title={t.extensions.emptyMcp} />
            ) : (
              <div className="ah-card-grid">
                {mcps.map((m) => (
                  <div key={m.id} className="ui-card ui-card-interactive">
                    <div className="ui-card-header">
                      <VendorBadge vendor={m.vendor} />
                      <Badge tone="neutral" mono>
                        {m.transport} · {m.scope}
                      </Badge>
                    </div>

                    <div className="ui-card-title">
                      <Server size={14} color="var(--accent)" />
                      <span>{m.name}</span>
                    </div>

                    <div
                      style={{
                        fontFamily: "var(--font-mono)",
                        fontSize: 11.5,
                        background: "var(--bg-code)",
                        border: "1px solid var(--border-subtle)",
                        borderRadius: "var(--radius-sm)",
                        padding: "7px 10px",
                        color: "var(--text-secondary)",
                        wordBreak: "break-all",
                        flex: 1,
                      }}
                    >
                      {m.url ? `URL: ${m.url}` : `${m.command || ""} ${(m.args || []).join(" ")}`.trim()}
                    </div>

                    {m.env_keys.length > 0 && (
                      <div>
                        <Badge tone="warning">
                          <Shield size={10.5} />
                          <span>
                            {fmt(t.extensions.envRedactedLabel, {
                              keys: m.env_keys.join(", "),
                            })}
                          </span>
                        </Badge>
                      </div>
                    )}

                    {m.scope === "global" && (
                      <div style={{ paddingTop: 2 }}>
                        <Button
                          size="sm"
                          variant="danger"
                          icon={<Trash2 size={12} />}
                          onClick={() => handleDeleteMcp(m)}
                        >
                          {t.common.remove}
                        </Button>
                      </div>
                    )}
                  </div>
                ))}
              </div>
            ))}
        </div>
      </div>

      <SkillDistributeModal
        open={skillModalOpen}
        initialName={editingSkillName}
        initialContent={editingSkillContent}
        onClose={() => setSkillModalOpen(false)}
        onSaved={reloadAll}
      />

      <McpDistributeModal
        open={mcpModalOpen}
        onClose={() => setMcpModalOpen(false)}
        onSaved={reloadAll}
      />
    </main>
  );
}
