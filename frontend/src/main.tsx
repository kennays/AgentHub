import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import "./styles/app.css";
import { installGlobalErrorHandlers } from "./api/logger";
import { ErrorBoundary } from "./components/ErrorBoundary";
import { App } from "./App";

installGlobalErrorHandlers();

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <ErrorBoundary>
      <App />
    </ErrorBoundary>
  </StrictMode>,
);
