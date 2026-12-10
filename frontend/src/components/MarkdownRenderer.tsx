import { useMemo } from "react";
import MarkdownIt, { type PluginWithOptions } from "markdown-it";
import mkKatex from "@vscode/markdown-it-katex";
import DOMPurify from "dompurify";
import "katex/dist/katex.min.css";

const md = new MarkdownIt({
  html: false,
  linkify: true,
  breaks: true,
});

const katexPlugin =
  (mkKatex as unknown as { default?: PluginWithOptions }).default ||
  (mkKatex as unknown as PluginWithOptions);
md.use(katexPlugin, { throwOnError: false });

export function MarkdownRenderer({ content }: { content: string }) {
  const safeHtml = useMemo(() => {
    const rendered = md.render(content || "");
    return DOMPurify.sanitize(rendered, {
      ADD_TAGS: ["math", "semantics", "mrow", "mi", "mo", "mn", "msup", "msub", "mfrac", "msqrt", "annotation"],
      ADD_ATTR: ["xmlns", "encoding", "display", "target"],
    });
  }, [content]);

  return <div className="sv-markdown" dangerouslySetInnerHTML={{ __html: safeHtml }} />;
}
