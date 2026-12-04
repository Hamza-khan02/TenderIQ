/// <reference types="vitest/config" />
import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import type { ServerResponse } from "node:http";
import { fileURLToPath } from "node:url";
import { defineConfig, loadEnv, type ProxyOptions } from "vite";

// The browser only ever calls /api on this origin. The dev/preview server forwards it to the
// FastAPI backend and adds the access token itself, so BACKEND_URL and APP_ACCESS_TOKEN (no
// VITE_ prefix, read here in Node) never reach the browser bundle.
export default defineConfig(({ mode }) => {
  const env = { ...loadEnv(mode, process.cwd(), ""), ...process.env };
  const backend = (env.BACKEND_URL || "http://127.0.0.1:8000").replace(/\/$/, "");
  const token = env.APP_ACCESS_TOKEN || "";

  const api: ProxyOptions = {
    target: backend,
    changeOrigin: true,
    headers: token ? { Authorization: `Bearer ${token}` } : undefined,
    proxyTimeout: 30 * 60 * 1000,          // batches stream for minutes
    timeout: 30 * 60 * 1000,
    configure: (proxy) => {
      proxy.on("error", (_err, _req, res) => {
        const response = res as ServerResponse;
        if (typeof response.writeHead !== "function" || response.headersSent) return;
        response.writeHead(502, { "Content-Type": "application/json" });
        response.end(JSON.stringify({
          detail: "The DGMarket AI backend is not reachable. Start it with: uvicorn app.main:app --port 8000",
        }));
      });
    },
  };

  return {
    plugins: [react(), tailwindcss()],
    resolve: { alias: { "@": fileURLToPath(new URL("./", import.meta.url)) } },
    server: { host: "127.0.0.1", port: 8080, strictPort: true, proxy: { "/api": api } },
    preview: { host: "127.0.0.1", port: 8080, strictPort: true, proxy: { "/api": api } },
    test: {
      environment: "jsdom",
      setupFiles: ["./tests/setup.ts"],
      include: ["tests/**/*.test.{ts,tsx}"],
    },
  };
});
