import { defineConfig, type ProxyOptions } from "vite";
import react from "@vitejs/plugin-react";

// Dev: `npm run dev` serves the UI on :5173 and proxies /api to the local server (FINBOARD_API, default :8765).
// Build: `npm run build` writes dist/, which backend/finboard/api/server.py serves at http://127.0.0.1:8765.
// Client-side routes fall back to index.html (Vite's default SPA behaviour in dev and preview).
const api = process.env.FINBOARD_API || "http://127.0.0.1:8765";

// The API accepts only its own Host and, for writes, its own Origin (docs/API.md "Security"). changeOrigin fixes Host.
// Origin is rewritten ONLY for requests that are same-origin to this dev server (the page itself); a request from any
// other site keeps its Origin, so the API's CSRF check still rejects it.
const apiProxy: ProxyOptions = {
  target: api,
  changeOrigin: true,
  configure: proxy => {
    proxy.on("proxyReq", (proxyReq, req) => {
      const origin = req.headers.origin;
      if (origin && origin === `http://${req.headers.host}`) proxyReq.setHeader("origin", new URL(api).origin);
    });
  },
};

export default defineConfig({
  plugins: [react()],
  server: { host: "127.0.0.1", port: 5173, proxy: { "/api": apiProxy }, open: false },
  preview: { host: "127.0.0.1", proxy: { "/api": apiProxy } },
  build: {
    outDir: "dist",
    emptyOutDir: true,
    target: "es2022",
    chunkSizeWarningLimit: 300,
    rollupOptions: {
      output: {
        manualChunks: {
          react: ["react", "react-dom", "react-dom/client", "wouter"],
          motion: ["motion"],
          d3: ["d3-scale", "d3-shape", "d3-hierarchy"],
        },
      },
    },
  },
});
