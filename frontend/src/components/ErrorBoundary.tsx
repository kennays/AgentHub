import { Component, type ErrorInfo, type ReactNode } from "react";
import { AlertOctagon, RotateCcw } from "lucide-react";
import { reportFrontendLog } from "../api/logger";
import { enUS } from "../i18n/locales/en-US";
import { jaJP } from "../i18n/locales/ja-JP";
import { koKR } from "../i18n/locales/ko-KR";
import { zhCN } from "../i18n/locales/zh-CN";
import { zhTW } from "../i18n/locales/zh-TW";
import type { LocaleId } from "../i18n/types";

interface Props {
  children: ReactNode;
}

interface State {
  hasError: boolean;
  errorMsg: string;
}

function getFallbackStrings() {
  try {
    const loc = (localStorage.getItem("agenthub.locale") || "zh-CN") as LocaleId;
    const map = { "zh-CN": zhCN, "en-US": enUS, "zh-TW": zhTW, "ja-JP": jaJP, "ko-KR": koKR };
    return (map[loc] || zhCN).app.errorBoundary;
  } catch {
    return zhCN.app.errorBoundary;
  }
}

export class ErrorBoundary extends Component<Props, State> {
  state: State = { hasError: false, errorMsg: "" };

  static getDerivedStateFromError(error: Error): State {
    return { hasError: true, errorMsg: error.message || String(error) };
  }

  componentDidCatch(error: Error, info: ErrorInfo): void {
    reportFrontendLog({
      level: "ERROR",
      event: "frontend.react_boundary_crash",
      message: error.message || "React component render failure",
      stack: `${error.stack || ""}\n${info.componentStack || ""}`.trim(),
    });
  }

  render(): ReactNode {
    if (this.state.hasError) {
      const copy = getFallbackStrings();
      return (
        <div
          style={{
            height: "100vh",
            display: "flex",
            alignItems: "center",
            justifyContent: "center",
            background: "var(--bg-app, #0d0f13)",
            color: "var(--text-primary, #eef1f6)",
            padding: 24,
          }}
        >
          <div className="ui-card" style={{ maxWidth: 540, borderColor: "var(--danger-border)" }}>
            <div className="ui-card-title" style={{ color: "var(--danger-text)" }}>
              <AlertOctagon size={18} />
              <span>{copy.title}</span>
            </div>
            <div
              style={{
                fontSize: "var(--text-xs)",
                fontFamily: "var(--font-mono)",
                background: "var(--bg-code)",
                padding: "10px 12px",
                borderRadius: "var(--radius-sm)",
                wordBreak: "break-word",
              }}
            >
              {this.state.errorMsg}
            </div>
            <div className="ui-card-desc">{copy.logHint}</div>
            <div>
              <button
                type="button"
                className="ui-btn ui-btn-md ui-btn-primary"
                onClick={() => this.setState({ hasError: false, errorMsg: "" })}
              >
                <RotateCcw size={13} />
                <span>{copy.retryBtn}</span>
              </button>
            </div>
          </div>
        </div>
      );
    }
    return this.props.children;
  }
}
