import { defineConfig } from "@playwright/test";
import { tmpdir } from "node:os";
import { join } from "node:path";

export default defineConfig({
  workers: process.env.CI ? 2 : undefined,
  outputDir: join(tmpdir(), "szzsbj-playwright-test-results"),
  testDir: "./e2e",
  use: {
    baseURL: "http://127.0.0.1:4173",
  },
  webServer: {
    // Journal tests intercept the API. The developer demo uses a different data contract.
    env: { VITE_FINANCE_CASH_SOURCE: "api" },
    command: "npm run dev -- --host 127.0.0.1 --port 4173 --strictPort",
    url: "http://127.0.0.1:4173",
    reuseExistingServer: !process.env.CI,
  },
});
