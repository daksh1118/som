import { defineConfig, devices } from "@playwright/test";

// End-to-end: a real browser performs the SMART EHR launch against a fake SMART authorization
// server, gets a signed token the real agent API accepts, and the UI renders real check results.
// Locally the installed Microsoft Edge is used (PW_CHANNEL=msedge); CI uses Playwright's Chromium.
const API_PORT = Number(process.env.SOM_E2E_API_PORT ?? 18000);
const channel = process.env.PW_CHANNEL;

export default defineConfig({
  testDir: "./e2e",
  timeout: 60_000,
  expect: { timeout: 15_000 },
  fullyParallel: false,
  workers: 1,
  retries: process.env.CI ? 1 : 0,
  reporter: process.env.CI ? [["list"], ["html", { open: "never", outputFolder: "playwright-report" }]] : "list",
  use: {
    baseURL: "http://localhost:5173",
    trace: "retain-on-failure",
    ...(channel ? { channel } : {}),
  },
  projects: [{ name: "chromium", use: { ...devices["Desktop Chrome"], ...(channel ? { channel } : {}) } }],
  webServer: [
    {
      command: "uv run python -m tests.e2e.stack",
      cwd: "..",
      url: `http://127.0.0.1:${API_PORT}/health/live`,
      timeout: 180_000,
      reuseExistingServer: !process.env.CI,
      stdout: "pipe",
    },
    {
      command: "npm run dev",
      url: "http://localhost:5173/launch.html",
      env: { SOM_API_URL: `http://127.0.0.1:${API_PORT}` },
      timeout: 120_000,
      reuseExistingServer: !process.env.CI,
    },
  ],
});
