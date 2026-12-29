import { mkdirSync } from "node:fs";
import { dirname } from "node:path";

import { type FullConfig, request } from "@playwright/test";

export const AUTH_STATE = "e2e/.auth/state.json";

/**
 * Con la password impostata i test accedono prima, con la password in E2E_PASSWORD (la passa
 * chi lancia i test; non è salvata da nessuna parte, solo la sessione in e2e/.auth/, ignorata
 * da git). Senza password impostata non serve niente.
 */
export default async function globalSetup(config: FullConfig) {
  const baseURL = config.projects[0].use.baseURL ?? "http://localhost:3010";
  const context = await request.newContext({ baseURL });
  mkdirSync(dirname(AUTH_STATE), { recursive: true });
  const status = (await (await context.get("/api/auth/status")).json()) as { enabled: boolean };
  if (status.enabled) {
    const password = process.env.E2E_PASSWORD;
    if (!password) {
      throw new Error("La password dell'app è impostata: lancia i test con E2E_PASSWORD=<password> npm run e2e");
    }
    const login = await context.post("/api/auth/login", { data: { password } });
    if (!login.ok()) throw new Error(`Accesso non riuscito (${login.status()}): controlla E2E_PASSWORD`);
  }
  await context.storageState({ path: AUTH_STATE });
  await context.dispose();
}
