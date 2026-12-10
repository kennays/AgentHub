import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// Strictly separated Frontend <-> Backend config:
// In dev mode (`npm run dev`), Vite runs on :5173 and proxies `/api` to FastAPI `:8765`.
export default defineConfig({
  plugins: [react()],
  server: {
    host: "127.0.0.1",
    port: 5173,
    proxy: {
      "/api": {
        target: process.env.VITE_API_ORIGIN || "http://127.0.0.1:8765",
        changeOrigin: true,
      },
    },
  },
  build: {
    outDir: "dist",
    emptyOutDir: true,
  },
});
