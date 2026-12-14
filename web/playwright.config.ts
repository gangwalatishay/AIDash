import { defineConfig, devices } from "@playwright/test";

/**
 * E2E runs against a real stack (API + worker + Postgres + Redis + SPA).
 * Locally: start the backend and `npm run dev`, then `npm run e2e`.
 * CI: see .github/workflows/ci.yml, which boots the stack before running this.
 */
export default defineConfig({
  testDir: "./e2e",
  timeout: 180_000,
  expect: { timeout: 30_000 },
  fullyParallel: false,
  retries: process.env.CI ? 1 : 0,
  reporter: process.env.CI ? [["list"], ["html", { open: "never" }]] : "list",
  use: {
    baseURL: process.env.E2E_BASE_URL ?? "http://localhost:5173",
    trace: "retain-on-failure",
    screenshot: "only-on-failure",
    acceptDownloads: true,
  },
  projects: [{ name: "chromium", use: { ...devices["Desktop Chrome"] } }],
});
