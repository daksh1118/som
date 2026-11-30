/// <reference types="vitest/config" />
import react from "@vitejs/plugin-react";
import { resolve } from "node:path";
import { defineConfig } from "vite";

// The app and the agent API are served from one origin (ingress in deployment, this proxy in
// development), so no CORS is configured on the API and tokens never leave that origin.
const api = process.env.SOM_API_URL ?? "http://127.0.0.1:8000";

export default defineConfig(({ mode }) => ({
  plugins: [react()],
  // The MSW worker exists only in demo builds; clinical builds ship no mock code or worker.
  publicDir: mode === "demo" ? "demo-public" : false,
  server: {
    port: 5173,
    strictPort: true,
    proxy: { "/v1": api, "/health": api },
  },
  build: {
    sourcemap: false,
    rollupOptions: {
      input: { main: resolve(__dirname, "index.html"), launch: resolve(__dirname, "launch.html") },
    },
  },
  test: {
    environment: "jsdom",
    globals: true,
    include: ["src/**/*.test.{ts,tsx}"], // e2e/ is Playwright's (npm run e2e)
    setupFiles: ["./src/test/setup.ts"],
    css: false,
    restoreMocks: true,
    testTimeout: 15_000,
    coverage: {
      provider: "v8",
      include: ["src/**/*.{ts,tsx}"],
      exclude: ["src/**/*.test.{ts,tsx}", "src/test/**", "src/api/schema.d.ts", "src/main.tsx", "src/launch.ts", "src/mocks/browser.ts"],
      thresholds: { lines: 85, branches: 80, functions: 85, statements: 85 },
    },
  },
}));
