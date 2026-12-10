import { useState } from "react";
import { Check, Copy } from "lucide-react";
import { useI18n } from "../../i18n/I18nProvider";
import { Button } from "./Button";

export function CopyBlock({
  text,
  onCopied,
}: {
  text: string;
  onCopied?: () => void;
}) {
  const { t } = useI18n();
  const [copied, setCopied] = useState(false);

  const handleCopy = async () => {
    try {
      await navigator.clipboard.writeText(text);
      setCopied(true);
      onCopied?.();
      window.setTimeout(() => setCopied(false), 1600);
    } catch {
      // ignore clipboard errors
    }
  };

  return (
    <div className="ui-copy-block">
      <code className="ui-copy-block-text">{text}</code>
      <Button
        size="sm"
        variant={copied ? "active-soft" : "secondary"}
        icon={copied ? <Check size={12} /> : <Copy size={12} />}
        onClick={handleCopy}
      >
        {copied ? t.common.copied : t.common.copy}
      </Button>
    </div>
  );
}
