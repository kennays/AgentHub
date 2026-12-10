import { useCallback, useMemo, type MouseEvent } from "react";
import MarkdownIt, { type PluginWithOptions } from "markdown-it";
import mkKatex from "@vscode/markdown-it-katex";
import DOMPurify from "dompurify";
import "katex/dist/katex.min.css";
import { useI18n } from "../i18n/I18nProvider";

function escapeHtml(raw: string): string {
  return raw
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function createMarkdownEngine(copyLabel: string): MarkdownIt {
  const engine = new MarkdownIt({
    html: false,
    linkify: true,
    breaks: true,
  });

  const katexPlugin =
    (mkKatex as unknown as { default?: PluginWithOptions }).default ||
    (mkKatex as unknown as PluginWithOptions);
  engine.use(katexPlugin, { throwOnError: false });

  engine.renderer.rules.fence = (tokens, idx) => {
    const token = tokens[idx];
    const lang = (token.info || "").trim().split(/\s+/)[0] || "code";
    const escapedCode = escapeHtml(token.content);
    const escapedLang = escapeHtml(lang);
    const escapedCopy = escapeHtml(copyLabel);
    return (
      `<div class="ah-code-fence">` +
      `<div class="ah-code-fence-bar">` +
      `<span>${escapedLang}</span>` +
      `<button type="button" class="ah-code-copy-btn" data-copy-code="1">${escapedCopy}</button>` +
      `</div>` +
      `<pre><code>${escapedCode}</code></pre>` +
      `</div>`
    );
  };

  return engine;
}

export function MarkdownRenderer({ content }: { content: string }) {
  const { t } = useI18n();

  const engine = useMemo(() => createMarkdownEngine(t.common.copy), [t.common.copy]);

  const safeHtml = useMemo(() => {
    const rendered = engine.render(content || "");
    return DOMPurify.sanitize(rendered, {
      ADD_TAGS: [
        "button",
        "math",
        "semantics",
        "mrow",
        "mi",
        "mo",
        "mn",
        "msup",
        "msub",
        "mfrac",
        "msqrt",
        "annotation",
      ],
      ADD_ATTR: ["xmlns", "encoding", "display", "target", "type", "data-copy-code"],
    });
  }, [content, engine]);

  const handleContainerClick = useCallback(
    (e: MouseEvent<HTMLDivElement>) => {
      const btn = (e.target as HTMLElement).closest<HTMLButtonElement>("[data-copy-code]");
      if (!btn) return;
      const fence = btn.closest(".ah-code-fence");
      const codeEl = fence?.querySelector("pre code");
      if (!codeEl) return;
      navigator.clipboard
        .writeText(codeEl.textContent || "")
        .then(() => {
          btn.textContent = t.common.copied;
          window.setTimeout(() => {
            btn.textContent = t.common.copy;
          }, 1500);
        })
        .catch(() => {});
    },
    [t.common.copied, t.common.copy],
  );

  return (
    <div
      className="ah-markdown"
      onClick={handleContainerClick}
      dangerouslySetInnerHTML={{ __html: safeHtml }}
    />
  );
}
