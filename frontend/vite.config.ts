import fs from "node:fs";
import path from "node:path";
import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

const vitePort = Number(process.env.VITE_PORT || 5173);
const apiOrigin = process.env.VITE_API_ORIGIN || "http://127.0.0.1:8765";
const tokenFilePath = path.resolve(process.cwd(), "..", process.env.AGENTHUB_DATA_DIR || "data", ".api_token");

let cachedFileToken = "";
let cachedFileMtime = -1;

function resolveDevApiToken(): string {
  const envToken = (process.env.AGENTHUB_API_TOKEN || "").trim();
  if (envToken) {
    return envToken;
  }
  try {
    const st = fs.statSync(tokenFilePath);
    if (st.mtimeMs !== cachedFileMtime) {
      cachedFileToken = fs.readFileSync(tokenFilePath, "utf-8").trim();
      cachedFileMtime = st.mtimeMs;
    }
    return cachedFileToken;
  } catch {
    return "";
  }
}

export default defineConfig({
  plugins: [react()],
  server: {
    host: "127.0.0.1",
    port: vitePort,
    strictPort: true,
    hmr: {
      host: "127.0.0.1",
      port: vitePort,
    },
    proxy: {
      "/api": {
        target: apiOrigin,
        changeOrigin: true,
        configure: (proxy) => {
          proxy.on("proxyReq", (proxyReq) => {
            const token = resolveDevApiToken();
            if (token && !proxyReq.getHeader("x-agenthub-token")) {
              proxyReq.setHeader("X-AgentHub-Token", token);
            }
          });
        },
      },
    },
  },
  build: {
    outDir: "dist",
    emptyOutDir: true,
    rollupOptions: {
      output: {
        manualChunks: {
          react: ["react", "react-dom", "@tanstack/react-query"],
          markdown: ["markdown-it", "@vscode/markdown-it-katex", "katex", "dompurify"],
          icons: ["lucide-react"],
        },
      },
    },
  },
});
