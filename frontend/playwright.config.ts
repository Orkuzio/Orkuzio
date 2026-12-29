import { defineConfig, devices } from "@playwright/test";

/**
 * Test end-to-end dell'interfaccia (piano, evoluzione 7). Girano contro l'app avviata
 * (servizi o `make frontend` + `make backend`): `npm run e2e`, oppure `make e2e`.
 * Indirizzo diverso: E2E_BASE_URL=http://localhost:3011 npm run e2e
 * Con la password impostata: E2E_PASSWORD=<password> npm run e2e (accesso in global-setup.ts).
 */
export default defineConfig({
  testDir: "./e2e",
  timeout: 30_000,
  expect: { timeout: 8_000 },
  fullyParallel: false,
  workers: 1,
  retries: 0,
  reporter: [["list"]],
  globalSetup: "./e2e/global-setup.ts",
  use: {
    storageState: "e2e/.auth/state.json",
    baseURL: process.env.E2E_BASE_URL ?? "http://localhost:3010",
    locale: "it-IT",
    viewport: { width: 1400, height: 850 },
    trace: "retain-on-failure",
  },
  projects: [{ name: "chromium", use: { ...devices["Desktop Chrome"], viewport: { width: 1400, height: 850 } } }],
});
