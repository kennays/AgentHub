import { Component, type ErrorInfo, type ReactNode } from "react";
import { reportFrontendLog } from "../api/logger";

interface Props {
  children: ReactNode;
}

interface State {
  hasError: boolean;
  errorMsg: string;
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
      return (
        <div
          style={{
            height: "100vh",
            display: "flex",
            alignItems: "center",
            justifyContent: "center",
            background: "var(--bg-app, #0f1117)",
            color: "var(--text-primary, #e6edf3)",
            padding: 24,
          }}
        >
          <div
            style={{
              maxWidth: 540,
              padding: 24,
              borderRadius: 12,
              border: "1px solid var(--danger, #ef4444)",
              background: "var(--bg-sidebar, #161b22)",
              display: "flex",
              flexDirection: "column",
              gap: 12,
            }}
          >
            <strong style={{ fontSize: 16 }}>⚠️ 界面渲染发生异常（已自动记录至本地日志中心）</strong>
            <div style={{ fontSize: 12.5, opacity: 0.85, wordBreak: "break-word" }}>
              {this.state.errorMsg}
            </div>
            <div style={{ fontSize: 12, opacity: 0.7 }}>
              详细堆栈已写入 <code>logs/error.log</code> 与 <code>logs/agenthub.jsonl</code>。
            </div>
            <div>
              <button
                className="ctrl-btn ctrl-btn-primary"
                onClick={() => this.setState({ hasError: false, errorMsg: "" })}
              >
                重试恢复界面
              </button>
            </div>
          </div>
        </div>
      );
    }
    return this.props.children;
  }
}
