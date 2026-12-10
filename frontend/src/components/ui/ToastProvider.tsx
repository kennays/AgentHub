import { createContext, useCallback, useContext, useMemo, useState, type ReactNode } from "react";
import { AlertTriangle, CheckCircle2, Info, X, XCircle } from "lucide-react";

export type ToastTone = "info" | "success" | "warning" | "error";

interface ToastItem {
  id: number;
  message: string;
  tone: ToastTone;
}

interface ToastContextValue {
  push: (message: string, tone?: ToastTone) => void;
  success: (message: string) => void;
  error: (message: string) => void;
  warning: (message: string) => void;
  info: (message: string) => void;
}

const ToastContext = createContext<ToastContextValue | null>(null);

let _nextId = 1;

export function ToastProvider({ children }: { children: ReactNode }) {
  const [items, setItems] = useState<ToastItem[]>([]);

  const dismiss = useCallback((id: number) => {
    setItems((cur) => cur.filter((x) => x.id !== id));
  }, []);

  const push = useCallback(
    (message: string, tone: ToastTone = "info") => {
      const id = _nextId++;
      setItems((cur) => [...cur.slice(-3), { id, message, tone }]);
      window.setTimeout(() => dismiss(id), 3600);
    },
    [dismiss],
  );

  const value = useMemo<ToastContextValue>(
    () => ({
      push,
      success: (msg) => push(msg, "success"),
      error: (msg) => push(msg, "error"),
      warning: (msg) => push(msg, "warning"),
      info: (msg) => push(msg, "info"),
    }),
    [push],
  );

  const renderIcon = (tone: ToastTone) => {
    if (tone === "success") return <CheckCircle2 size={15} color="var(--success-text)" style={{ flexShrink: 0, marginTop: 1 }} />;
    if (tone === "error") return <XCircle size={15} color="var(--danger-text)" style={{ flexShrink: 0, marginTop: 1 }} />;
    if (tone === "warning") return <AlertTriangle size={15} color="var(--warning-text)" style={{ flexShrink: 0, marginTop: 1 }} />;
    return <Info size={15} color="var(--accent)" style={{ flexShrink: 0, marginTop: 1 }} />;
  };

  return (
    <ToastContext.Provider value={value}>
      {children}
      {items.length > 0 && (
        <div className="ui-toast-stack">
          {items.map((item) => (
            <div key={item.id} className={`ui-toast ui-toast-${item.tone}`}>
              {renderIcon(item.tone)}
              <span style={{ flex: 1, lineHeight: 1.45, wordBreak: "break-word" }}>{item.message}</span>
              <button
                type="button"
                onClick={() => dismiss(item.id)}
                style={{
                  border: "none",
                  background: "transparent",
                  color: "var(--text-tertiary)",
                  cursor: "pointer",
                  padding: 2,
                  display: "flex",
                }}
              >
                <X size={13} />
              </button>
            </div>
          ))}
        </div>
      )}
    </ToastContext.Provider>
  );
}

export function useToast(): ToastContextValue {
  const ctx = useContext(ToastContext);
  if (!ctx) {
    throw new Error("useToast must be used within ToastProvider");
  }
  return ctx;
}
