import { defineConfig } from "@playwright/test";
export default defineConfig({
  testDir: "tests",
  testMatch: "*.spec.ts",
  workers: 1,
  timeout: 150000,
  expect: { timeout: 40000 },
  use: {
    baseURL: "http://127.0.0.1:13001",
    viewport: { width: 1440, height: 1000 },
    channel: process.env.AEGIS_BROWSER || "chrome",
    screenshot: "only-on-failure",
  },
  webServer: {
    command: "pnpm start",
    url: "http://127.0.0.1:13001",
    reuseExistingServer: false,
    timeout: 120000,
  },
});
