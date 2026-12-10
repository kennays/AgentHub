import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

const vitePort = Number(process.env.VITE_PORT || 5173);
const apiOrigin = process.env.VITE_API_ORIGIN || "http://127.0.0.1:8765";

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
      },
    },
  },
  build: {
    outDir: "dist",
    emptyOutDir: true,
    rollupOptions: {
      output: {
        manualChunks: {
          react: ["react", "react-dom"],
          markdown: ["markdown-it", "@vscode/markdown-it-katex", "katex", "dompurify"],
          icons: ["lucide-react"],
        },
      },
    },
  },
});
