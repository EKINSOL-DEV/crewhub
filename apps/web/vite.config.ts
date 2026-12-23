import { fileURLToPath } from "node:url";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

/* Ports are env-overridable so parallel lanes never collide (PLAN §8, DEV-RULES):
   CHL_WEB_PORT (dev server), CHL_PREVIEW_PORT (vite preview, the picture scripts), CHL_API_PORT (the API
   or the Playwright mock that /api is proxied to). */
const webPort = Number(process.env.CHL_WEB_PORT ?? 5173);
const previewPort = Number(process.env.CHL_PREVIEW_PORT ?? 5199);
const apiTarget = `http://127.0.0.1:${Number(process.env.CHL_API_PORT ?? 8000)}`;
const proxy = { "/api": { target: apiTarget, changeOrigin: false } };

/* CL-259: plugin screens live in the repo's plugins/<id>/web (outside apps/web) and are built with the app. `@plugins`
   reaches that folder (and `server.fs.allow` lets the dev server read it), `@crewhub/plugin-sdk` is the one module a plugin
   imports, and react is resolved from here for files outside this package. */
const pluginsDir = fileURLToPath(new URL("../../plugins", import.meta.url));
const configDir = fileURLToPath(new URL("../../config", import.meta.url)); // CL-369: a unit test reads the starter ticket templates
const docsDir = fileURLToPath(new URL("../../docs", import.meta.url)); // CL-423: the Help section on crewhub mcp reads docs/mcp.md
const sdk = fileURLToPath(new URL("./src/plugins/sdk.ts", import.meta.url));
/* CL-860: what only the pages of a built-in plugin use. A longer name stands before the shorter one it starts with. */
const sdkPages = fileURLToPath(new URL("./src/plugins/sdkPages.ts", import.meta.url));
const sdkGraph = fileURLToPath(new URL("./src/plugins/sdkGraph.ts", import.meta.url));

export default defineConfig({
  plugins: [react()],
  resolve: { alias: { "@plugins": pluginsDir, "@crewhub/plugin-sdk/pages": sdkPages, "@crewhub/plugin-sdk/graph": sdkGraph, "@crewhub/plugin-sdk": sdk }, dedupe: ["react", "react-dom"] },
  server: { host: "127.0.0.1", port: webPort, proxy, fs: { allow: [".", pluginsDir, configDir, docsDir] } },
  preview: { host: "127.0.0.1", port: previewPort, proxy },
  test: {
    environment: "jsdom",
    globals: true,
    setupFiles: ["./src/test-setup.ts"],
    include: ["src/**/*.test.{ts,tsx}"],
  },
});
