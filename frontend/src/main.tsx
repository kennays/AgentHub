import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import "./theme/index.css";
import { installGlobalErrorHandlers } from "./api/logger";
import { App } from "./App";
import { ErrorBoundary } from "./components/ErrorBoundary";
import { ConfirmProvider, ToastProvider } from "./components/ui";
import { I18nProvider } from "./i18n/I18nProvider";
import { ThemeProvider } from "./theme/ThemeProvider";

installGlobalErrorHandlers();

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <ErrorBoundary>
      <ThemeProvider>
        <I18nProvider>
          <ToastProvider>
            <ConfirmProvider>
              <App />
            </ConfirmProvider>
          </ToastProvider>
        </I18nProvider>
      </ThemeProvider>
    </ErrorBoundary>
  </StrictMode>,
);
