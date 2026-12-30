import { defineConfig } from "@playwright/test";
const packaged = process.env.AEGIS_PACKAGED === "1";
const port = Number(process.env.AEGIS_LOCAL_DASHBOARD_PORT || 13001);
const local = "http://127.0.0.1:" + port;
export default defineConfig({
  testDir: "tests",
  testMatch: "*.spec.ts",
  workers: 1,
  timeout: 150000,
  expect: { timeout: 40000 },
  use: {
    baseURL: packaged ? "http://127.0.0.1:23001" : local,
    viewport: { width: 1440, height: 1000 },
    channel: process.env.AEGIS_BROWSER || "chrome",
    screenshot: "only-on-failure",
  },
  webServer: packaged
    ? undefined
    : {
        command: "pnpm exec next start -H 127.0.0.1 -p " + port,
        url: local,
        reuseExistingServer: false,
        timeout: 120000,
      },
});
