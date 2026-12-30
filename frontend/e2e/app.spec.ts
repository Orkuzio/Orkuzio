import { networkInterfaces } from "node:os";

import { expect, test } from "@playwright/test";

/**
 * Percorsi principali dell'interfaccia sull'app vera. I test leggono e, quando creano qualcosa
 * (una routine), lo tolgono alla fine: nessun dato dell'utente viene cambiato.
 */

// Anche se un test fallisce a metà: l'app non deve restare ferma, né con le routine di prova.
test.afterEach(async ({ request }) => {
  const stop = (await (await request.get("/api/admin/emergency-stop")).json()) as { active: boolean; reason?: string };
  if (stop.active && stop.reason === "prova e2e") await request.post("/api/admin/emergency-stop", { data: { active: false, reason: "" } });
  const routines = (await (await request.get("/api/routines")).json()) as { id: string; name: string }[];
  for (const routine of routines) {
    if (/^E2E (annulla )?\d{13}$/.test(routine.name)) await request.delete(`/api/routines/${routine.id}`);
  }
});

test("header della chat: solo icone con tooltip, niente «Servizi»", async ({ page }) => {
  await page.goto("/");
  const header = page.locator("main header");
  await expect(header).toBeVisible();
  await expect(header.getByText("Servizi", { exact: true })).toHaveCount(0);
  await expect(header.getByText("Ragionamento", { exact: false })).toHaveCount(0);
  // Nessun elemento dell'header esce dalla sua riga (le icone non si sovrappongono).
  const box = await header.boundingBox();
  for (const child of await header.locator(":scope > *").all()) {
    const b = await child.boundingBox();
    if (b && box) expect(b.y + b.height).toBeLessThanOrEqual(box.y + box.height + 1);
  }
});

test("pannello File: l'indice si vede lì, con il tooltip sull'icona", async ({ page, request }) => {
  // Un browser nuovo non ha un workspace scelto: si prende il primo registrato.
  const workspaces = (await (await request.get("/api/workspaces")).json()) as { name: string }[];
  test.skip(workspaces.length === 0, "nessun workspace registrato");
  await page.goto("/");
  await page.getByRole("combobox", { name: "Workspace" }).click();
  await page.locator("[data-slot=select-item]", { hasText: workspaces[0].name }).first().click();
  const files = page.getByRole("button", { name: "File del progetto" });
  await files.hover();
  await expect(page.getByText("File del progetto: albero, indice")).toBeVisible();
  await files.click();
  await expect(page.getByText(/^(Indice|Indicizzo|Non indicizzato)/).first()).toBeVisible();
});

test("impostazioni: una pagina per sezione", async ({ page }) => {
  await page.goto("/settings");
  await expect(page).toHaveURL(/\/settings\/provider$/);
  await expect(page.getByRole("heading", { level: 1, name: "Provider di modelli" })).toBeVisible();
  await page.getByRole("navigation", { name: "Sezioni delle impostazioni" }).getByRole("link", { name: "Servizi collegati (MCP)" }).click();
  await expect(page).toHaveURL(/\/settings\/mcp$/);
  await expect(page.getByRole("heading", { level: 1, name: "Servizi collegati (MCP)" })).toBeVisible();
  // Il titolo è uno solo: la sezione non lo ripete.
  await expect(page.getByRole("heading", { name: "Servizi collegati (MCP)" })).toHaveCount(1);
  // Le altre sezioni non sono nella stessa pagina.
  await expect(page.getByText("Reset dei dati scelti")).toHaveCount(0);
  await expect(page.getByRole("button", { name: /Notion/ })).toBeVisible();
  await page.goto("/settings/non-esiste");
  await expect(page.getByText(/404|non trovata|could not be found/i).first()).toBeVisible();
});

test("aggiungi workspace: la cartella si sceglie navigando", async ({ page }) => {
  await page.goto("/");
  await page.getByRole("combobox", { name: "Workspace" }).click();
  await page.getByText("Aggiungi workspace…").click();
  const dialog = page.getByRole("dialog");
  await expect(dialog.getByText("Aggiungi workspace")).toBeVisible();
  await expect(dialog.getByRole("textbox", { name: "Cartella" })).toHaveCount(0); // niente campo di testo
  const first = dialog.locator("ul button").filter({ hasNotText: ".." }).first();
  const name = (await first.innerText()).split("\n")[0].trim();
  await first.click();
  await expect(dialog.getByText(`Scelta: `)).toContainText(name);
  await expect(dialog.getByPlaceholder(`Predefinito: ${name}`)).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(dialog).toBeHidden();
});

test("routine: crea da un modello, poi elimina con la conferma", async ({ page }) => {
  await page.goto("/routines");
  await expect(page.getByRole("heading", { name: "Routine" })).toBeVisible();
  await page.getByRole("button", { name: /Attività aperte/ }).click();
  const dialog = page.getByRole("dialog");
  const name = `E2E ${Date.now()}`;
  await dialog.getByRole("textbox").first().fill(name);
  await dialog.getByRole("button", { name: "Salva" }).click();
  const row = page.locator("li", { hasText: name });
  await expect(row).toBeVisible();
  await expect(row.getByText(/Prossima:/)).toBeVisible();
  await row.getByRole("button", { name: "Elimina" }).click();
  const confirm = page.getByRole("dialog");
  await expect(confirm.getByText("Eliminare la routine?")).toBeVisible();
  await confirm.getByRole("button", { name: "Elimina" }).click();
  await expect(row).toHaveCount(0);
});

test("conferme: Annulla non cancella niente", async ({ page }) => {
  await page.goto("/routines");
  await page.getByRole("button", { name: /Test rotti/ }).click();
  const name = `E2E annulla ${Date.now()}`;
  const dialog = page.getByRole("dialog");
  await dialog.getByRole("textbox").first().fill(name);
  await dialog.getByRole("button", { name: "Salva" }).click();
  const row = page.locator("li", { hasText: name });
  await row.getByRole("button", { name: "Elimina" }).click();
  await page.getByRole("dialog").getByRole("button", { name: "Annulla" }).click();
  await expect(row).toBeVisible();
  // Pulizia.
  await row.getByRole("button", { name: "Elimina" }).click();
  await page.getByRole("dialog").getByRole("button", { name: "Elimina" }).click();
  await expect(row).toHaveCount(0);
});

test("memoria: il pannello «Da rivedere» c'è con l'esito dell'ultimo controllo", async ({ page }) => {
  await page.goto("/memory");
  await expect(page.getByRole("heading", { name: /Da rivedere/ })).toBeVisible();
  await expect(page.getByText(/Ultimo controllo/)).toBeVisible();
  await expect(page.getByRole("button", { name: /Controlla ora/ })).toBeVisible();
});

test("monitor: la coda dei lavori e chi ha la GPU", async ({ page }) => {
  await page.goto("/monitor");
  await expect(page.getByRole("heading", { name: "Coda dei lavori" })).toBeVisible();
  await expect(page.getByText(/GPU a:/)).toBeVisible();
});

test("privacy del workspace: un solo interruttore, nell'header", async ({ page, request }) => {
  const workspaces = (await (await request.get("/api/workspaces")).json()) as {
    name: string;
    privacy_policy: string;
  }[];
  const local = workspaces.find((w) => w.privacy_policy === "local_only");
  test.skip(!local, "nessun workspace solo locale");
  await page.goto("/");
  await page.getByRole("combobox", { name: "Workspace" }).click();
  await page.locator("[data-slot=select-item]", { hasText: local!.name }).first().click();
  const toggles = page.getByRole("button", { name: /Workspace (solo locale|aperto al cloud)/ });
  await expect(toggles).toHaveCount(1);
  await expect(page.locator("main header").getByRole("button", { name: "Workspace solo locale" })).toBeVisible();
  // Verso il cloud chiede conferma: «Annulla» lascia tutto com'era.
  await toggles.click();
  await expect(page.getByRole("dialog").getByText("Ammettere i modelli cloud?")).toBeVisible();
  await page.getByRole("dialog").getByRole("button", { name: "Annulla" }).click();
  await expect(page.locator("main header").getByRole("button", { name: "Workspace solo locale" })).toBeVisible();
});

test("arresto di emergenza: dal Monitor, banner ovunque, Riprendi, e traccia nel registro", async ({ page }) => {
  await page.goto("/monitor");
  await page.getByRole("button", { name: "Arresto di emergenza" }).click();
  const dialog = page.getByRole("dialog");
  await dialog.getByRole("textbox").fill("prova e2e");
  await dialog.getByRole("button", { name: "Ferma tutto" }).click();
  const banner = page.getByRole("alert").filter({ hasText: "Arresto di emergenza attivo" });
  await expect(banner).toBeVisible();
  await page.goto("/");
  await expect(banner).toBeVisible(); // in tutta l'app
  await banner.getByRole("button", { name: "Riprendi" }).click();
  await expect(banner).toBeHidden();
  await page.goto("/monitor");
  await expect(page.getByText("arresto di emergenza").first()).toBeVisible();
});

test("modalità Base: funzioni di tutti i giorni e arresto a portata di mano; Esperto mostra il resto", async ({ page }) => {
  await page.goto("/");
  const sidebar = page.getByRole("complementary", { name: "Barra laterale" });
  const sections = sidebar.getByRole("navigation", { name: "Sezioni" });
  for (const name of ["Tavolo di lavoro", "Memoria", "Monitor"]) await expect(sections.getByRole("link", { name })).toBeVisible();
  for (const name of ["Routine", "Traccia"]) await expect(sections.getByRole("link", { name })).toHaveCount(0);
  // Il segnale di stop c'è solo mentre qualcosa lavora.
  await page.waitForResponse("**/api/admin/emergency-stop");
  await expect(sidebar.getByRole("button", { name: "Ferma tutto" })).toHaveCount(0);
  await page.route("**/api/admin/emergency-stop", async (route) => {
    if (route.request().method() !== "GET") return route.continue();
    const response = await route.fetch();
    await route.fulfill({ response, json: { ...(await response.json()), working: true } });
  });
  await sidebar.getByRole("button", { name: "Ferma tutto" }).click();
  await page.getByRole("dialog").getByRole("textbox").fill("prova e2e");
  await page.getByRole("dialog").getByRole("button", { name: "Ferma tutto" }).click();
  const banner = page.getByRole("alert").filter({ hasText: "Arresto di emergenza attivo" });
  await expect(banner).toBeVisible();
  await expect(sidebar.getByRole("button", { name: "Ferma tutto" })).toHaveCount(0); // già fermo
  await banner.getByRole("button", { name: "Riprendi" }).click();
  await expect(banner).toBeHidden();
  await page.unroute("**/api/admin/emergency-stop");
  // Ctrl+K: le pagine avanzate non sono proposte, ma cercandole si trovano.
  await page.keyboard.press("Control+k");
  const palette = page.getByRole("dialog");
  await expect(palette.getByText("Monitor", { exact: true })).toBeVisible();
  await expect(palette.getByText("Traccia", { exact: true })).toHaveCount(0);
  await palette.getByRole("textbox").or(palette.getByRole("combobox")).fill("traccia");
  await expect(palette.getByText("Traccia", { exact: true })).toBeVisible();
  // Impostazioni: un link diretto apre anche una sezione nascosta, che resta nel menu.
  await page.goto("/settings/auto");
  const menu = page.getByRole("navigation", { name: "Sezioni delle impostazioni" });
  await expect(menu.getByRole("link", { name: "Modalità Auto" })).toBeVisible();
  await expect(menu.getByRole("link", { name: "Valutazione" })).toHaveCount(0);
  await page.goto("/settings/assistente");
  await expect(menu.getByRole("link", { name: "Assistente proattivo" })).toBeVisible();
  await expect(page.getByText(/^Sperimentale:/)).toBeVisible();
  // La stessa scelta vale per tutta l'app e resta dopo il ricaricamento.
  await page.getByRole("radio", { name: "Esperto" }).click();
  await expect(menu.getByRole("link", { name: "Valutazione" })).toBeVisible();
  await page.goto("/");
  await expect(sections.getByRole("link", { name: "Traccia" })).toBeVisible();
});

test("modalità Auto in Base: cloud con conferma; da solo parte solo con un tetto di spesa (senza salvare)", async ({ page, request }) => {
  const { models } = (await (await request.get("/api/models")).json()) as { models: unknown[] };
  await page.goto("/settings/auto");
  await expect(models.length ? page.getByText("Attiva", { exact: true }) : page.getByText(/^Nessun modello disponibile/)).toBeVisible();
  await expect(page.getByRole("button", { name: "Ottimizza automaticamente" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Predefinita" })).toHaveCount(0); // la scala è in Esperto
  await expect(page.getByRole("radio", { name: "Con conferma" })).toBeChecked();
  await expect(page.getByLabel("Tetto di spesa del mese")).toHaveCount(0);
  await page.getByRole("radio", { name: "Automatico" }).click();
  await expect(page.getByRole("radio", { name: "Automatico" })).toBeChecked();
  await expect(page.getByLabel("Budget cloud al giorno")).toHaveValue("100000");
  const save = page.getByRole("button", { name: "Salva", exact: true });
  await expect(save).toBeDisabled();
  await expect(page.getByText("Imposta un tetto di spesa per usare il cloud senza conferma.")).toBeVisible();
  await page.getByLabel("Tetto di spesa del mese").fill("5");
  await expect(save).toBeEnabled();
  await page.getByRole("radio", { name: "Esperto" }).click();
  await expect(page.getByRole("button", { name: "Predefinita" })).toBeVisible();
});

test("chat vuota: le scorciatoie preparano la richiesta senza inviarla", async ({ page, request }) => {
  const { models } = (await (await request.get("/api/models")).json()) as { models: unknown[] };
  test.skip(!models.length, "nessun modello");
  const [workspace] = (await (await request.get("/api/workspaces")).json()) as { id: string }[];
  await page.goto("/");
  await page.getByRole("button", { name: "Apri un progetto" }).click();
  await expect(page.getByRole("dialog").getByText("Aggiungi workspace")).toBeVisible();
  await page.evaluate((id) => window.localStorage.setItem("aiorch.workspace", id), workspace.id);
  await page.goto("/");
  await page.getByRole("button", { name: "Trova problemi" }).click();
  const field = page.locator("main textarea");
  await expect(field).toHaveValue(/^Cerca problemi in questo progetto/);
  await expect(field).toBeFocused();
  await page.getByRole("button", { name: "Pianifica una modifica" }).click();
  await expect(field).toHaveValue(/^Prepara un piano/);
});

const NEW_INSTALL = {
  pending: true, host: false, ollama: { url: "http://127.0.0.1:11434", reachable: false }, local_models: [] as string[], cloud_models: [] as string[],
  starters: [{ tag: "qwen3:8b", size_gb: 5.2, recommended: true }, { tag: "qwen3:4b", size_gb: 2.5, recommended: false }],
  vram_gb: 16, ram_gb: 32, memory_model: { tag: "bge-m3:latest", size_gb: 1.2, installed: false }, workspaces: 0,
};

test("primo avvio: la guida si apre da sola, trova Ollama, scarica solo con un clic e si chiude", async ({ page }) => {
  const setup = structuredClone(NEW_INSTALL);
  let pulled = "";
  let finished: unknown = null;
  await page.route("**/api/setup", (route) => route.fulfill({ json: setup }));
  await page.route("**/api/setup/ollama", (route) => { setup.ollama.reachable = true; return route.fulfill({ status: 204 }); });
  await page.route("**/api/setup/finish", (route) => { finished = route.request().postDataJSON(); setup.pending = false; return route.fulfill({ status: 204 }); });
  await page.route("**/api/models/library/pull", (route) => {
    const body = route.request().postDataJSON() as { model: string; bench: boolean };
    expect(body.bench).toBe(false);
    pulled = body.model;
    setup.local_models = [`@ollama/${body.model}`];
    return route.fulfill({ contentType: "text/event-stream", body: `event: done\ndata: ${JSON.stringify({ model: body.model, bench: null })}\n\n` });
  });
  await page.goto("/");
  await expect(page).toHaveURL(/\/benvenuto$/);
  await expect(page.getByText("Ollama non risponde.")).toBeVisible();
  await page.getByRole("button", { name: "Riprova" }).click();
  await expect(page.getByRole("button", { name: "Scarica bge-m3:latest" })).toBeVisible();
  expect(pulled).toBe("");
  await page.getByRole("button", { name: "Scarica qwen3:8b" }).click();
  await page.getByRole("combobox", { name: "Modello da cui partire" }).click();
  await page.getByRole("option", { name: "qwen3:8b" }).click();
  await page.getByRole("button", { name: "Aggiungi un servizio cloud" }).click();
  await expect(page.getByRole("dialog").getByLabel("Base URL")).toHaveValue("https://openrouter.ai/api/v1");
  await page.keyboard.press("Escape");
  await page.getByRole("button", { name: "Avanti" }).click();
  await page.getByRole("button", { name: /Scegli la cartella|Aggiungi un altro progetto/ }).click();
  await expect(page.getByRole("dialog").getByText("Aggiungi workspace")).toBeVisible();
  await page.keyboard.press("Escape");
  await page.getByRole("button", { name: "Avanti" }).click();
  await expect(page.getByLabel("Nuova password")).toBeVisible();
  await page.getByRole("button", { name: "Avanti" }).click();
  await page.getByRole("button", { name: "Inizia a usare ORKUZIO" }).click();
  await expect(page).toHaveURL(/\/$/);
  expect(finished).toEqual({ model: "@ollama/qwen3:8b" });
});

test("senza modelli: chat e tavolo dicono cosa scaricare e portano alla guida", async ({ page }) => {
  const setup = { ...structuredClone(NEW_INSTALL), pending: false };
  await page.route("**/api/setup", (route) => route.fulfill({ json: setup }));
  await page.route("**/api/models", (route) => route.fulfill({ json: { default: "", models: [] } }));
  const card = page.getByRole("region", { name: "Nessun modello" });
  await page.goto("/team");
  await expect(card).toBeVisible();
  await page.goto("/");
  await expect(card).toContainText("qwen3:8b");
  await expect(card).toContainText("Serve Ollama");
  await card.getByRole("button", { name: "Scegli i modelli" }).click();
  await expect(page).toHaveURL(/\/benvenuto$/);
});

test("scollegato il server senza modelli propri: si apre la guida", async ({ page }) => {
  await page.route("**/api/setup", (route) => route.fulfill({ json: { ...NEW_INSTALL, pending: false } }));
  const node = { role: "host", sharing: false, port: 8020, addresses: [], hosts: [], cloud_models: [], server_url: "http://10.0.0.2:8020", token: null };
  await page.route("**/api/node", (route) => route.fulfill({ json: node }));
  await page.route("**/api/node/connect", (route) => route.fulfill({ json: { ...node, role: "server", server_url: null } }));
  await page.goto("/settings/nodo");
  await page.getByRole("button", { name: "Scollega e torna autonomo" }).click();
  await expect(page).toHaveURL(/\/benvenuto$/);
});

const UPDATE = {
  version: "0.4.0", kind: "desktop", check: true, latest: "0.5.0", available: true, notes: "- Prima novità",
  url: "https://github.com/x/y", error: null, busy: 1,
};

test("aggiornamenti: avviso, novità e installazione solo dopo la conferma se c'è un lavoro in corso", async ({ page }) => {
  await page.addInitScript(() => {
    const w = window as unknown as { updates: number; orkuzioDesktop: unknown };
    w.updates = 0;
    w.orkuzioDesktop = { updateState: async () => ({ phase: "idle" }), onUpdate: () => () => {}, update: async () => { w.updates += 1; } };
  });
  await page.route("**/api/updates", (route) => route.fulfill({ json: UPDATE }));
  await page.goto("/");
  await page.getByRole("link", { name: "Novità e aggiornamento" }).click();
  await expect(page.getByText("Prima novità")).toBeVisible();
  const go = page.getByRole("button", { name: "Aggiorna e riavvia" });
  await go.click();
  await expect(page.getByText("C'è un lavoro al tavolo in corso")).toBeVisible();
  const count = () => page.evaluate(() => (window as unknown as { updates: number }).updates);
  expect(await count()).toBe(0);
  await go.click();
  await expect.poll(count).toBe(1);
  await page.goto("/");
  await page.getByRole("button", { name: "Nascondi l'avviso" }).click();
  await page.reload();
  await expect(page.getByRole("button", { name: "Modalità Auto" }).or(page.getByText("Di cosa ci occupiamo?")).first()).toBeVisible();
  await expect(page.getByRole("link", { name: "Novità e aggiornamento" })).toHaveCount(0);
});

test("aggiornamenti con Docker: si dà il comando, niente pulsante", async ({ page }) => {
  await page.route("**/api/updates", (route) => route.fulfill({ json: { ...UPDATE, kind: "docker" } }));
  await page.goto("/settings/aggiornamenti");
  await expect(page.getByText("orkuzio update")).toBeVisible();
  await expect(page.getByRole("button", { name: "Aggiorna e riavvia" })).toHaveCount(0);
});

test("specialisti: pagina nelle impostazioni con i predefiniti e le loro skill", async ({ page }) => {
  await page.goto("/settings/specialisti");
  await expect(page.getByRole("heading", { level: 1, name: "Specialisti" })).toBeVisible();
  for (const name of ["Angular", "WordPress", "Debug"]) await expect(page.getByText(name, { exact: true }).first()).toBeVisible();
  await expect(page.getByText(/code-review|Code review/).first()).toBeVisible();
});

test("chat: lo specialista si sceglie dall'header", async ({ page }) => {
  await page.goto("/");
  const picker = page.getByRole("combobox", { name: "Specialista", exact: true });
  await expect(picker).toBeVisible();
  // Stesso stile della tendina accanto.
  const look = (el: Element) => {
    const { height, borderRadius, backgroundColor, borderColor } = getComputedStyle(el);
    return { height, borderRadius, backgroundColor, borderColor };
  };
  expect(await picker.evaluate(look)).toEqual(await page.getByRole("combobox", { name: "Sorgente del modello" }).evaluate(look));
  await picker.click();
  await expect(page.getByRole("option", { name: /Automatico/ })).toHaveAttribute("aria-selected", "true");
  await page.getByRole("option", { name: /^Angular/ }).click();
  await expect(picker).toContainText("Angular");
  await picker.click();
  await page.getByRole("option", { name: /Automatico/ }).click();
  await expect(picker).toContainText("auto");
});

test("pannello Progetto: stack rilevato, specialista e convenzioni (senza salvare)", async ({ page, request }) => {
  const workspaces = (await (await request.get("/api/workspaces")).json()) as { name: string }[];
  test.skip(workspaces.length === 0, "nessun workspace registrato");
  await page.goto("/");
  await page.getByRole("combobox", { name: "Workspace" }).click();
  await page.locator("[data-slot=select-item]", { hasText: workspaces[0].name }).first().click();
  await page.getByRole("button", { name: "File del progetto" }).click();
  await page.getByRole("button", { name: "Progetto", exact: true }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog.getByText(/Stack · rilevato/)).toBeVisible();
  await expect(dialog.getByText("Specialista predefinito per le chat")).toBeVisible();
  await dialog.getByRole("button", { name: "Chiudi" }).click();
  await expect(dialog).toHaveCount(0);
});

test("senza password l'app non si apre dalla rete, anche con x-forwarded-for falso", async ({ request, baseURL }) => {
  const status = (await (await request.get("/api/auth/status")).json()) as { enabled: boolean };
  test.skip(status.enabled, "password impostata: la rete è aperta, come previsto");
  const lan = Object.values(networkInterfaces())
    .flat()
    .find((net) => net && net.family === "IPv4" && !net.internal)?.address;
  test.skip(!lan, "nessun indirizzo di rete");
  const port = new URL(baseURL ?? "http://localhost:3010").port || "3010";
  for (const path of ["/", "/api/workspaces"]) {
    const response = await request.get(`http://${lan}:${port}${path}`, { headers: { "x-forwarded-for": "127.0.0.1" } });
    expect(response.status(), path).toBe(403);
  }
  expect(await (await request.get(`http://${lan}:${port}/`)).text()).toContain("Accesso dalla rete bloccato");
});

test("attività: in corso, da approvare, modifiche recenti, coda e routine in una pagina", async ({ page }) => {
  await page.goto("/activity");
  await expect(page.getByRole("heading", { level: 1, name: "Attività" })).toBeVisible();
  for (const title of ["Lavori al tavolo in corso", "Da approvare", "Modifiche applicate di recente", "Lavori in background", "Routine"]) {
    await expect(page.getByRole("heading", { level: 2, name: title })).toBeVisible();
  }
  await expect(page.getByText(/in corso · \d+ da approvare/)).toBeVisible();
});

test("tavolo e routine: piano da approvare e routine che partono da un commit (senza salvare)", async ({ page }) => {
  await page.goto("/team");
  // Piano da approvare: la scelta predefinita (nessun agente lavora prima di «Approva e avvia»).
  await expect(page.getByRole("checkbox", { name: "Approva il piano prima di partire" })).toBeChecked();
  await page.goto("/routines");
  await page.getByRole("button", { name: "Nuova routine" }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog.getByRole("combobox", { name: "Chi esegue la routine" })).toBeVisible();
  await dialog.getByRole("combobox", { name: "Quando" }).click();
  await expect(page.getByRole("option", { name: "A ogni nuovo commit" })).toHaveCount(1);
  await page.getByRole("option", { name: "Quando cambiano i file" }).click();
  await expect(dialog.getByText("Parte 10 minuti dopo l'ultima modifica.")).toBeVisible();
  await page.keyboard.press("Escape");
});

test("traccia: richieste recenti e timeline con passi, strumenti e tempi", async ({ page, request }) => {
  await page.goto("/trace");
  await expect(page.getByRole("heading", { level: 1, name: "Traccia" })).toBeVisible();
  const recent = (await (await request.get("/api/trace")).json()) as { request_id: string }[];
  test.skip(recent.length === 0, "nessuna richiesta con traccia ancora");
  await page.goto(`/trace?r=${recent[0].request_id}`);
  await expect(page.getByText(/passi del\s+modello/)).toBeVisible();
});

test("sidebar: sezioni con etichetta, si chiude a icone, si allarga trascinando; titolo nell'header", async ({ page, request }) => {
  // Routine e Traccia compaiono solo in modalità «Esperto».
  await page.addInitScript(() => window.localStorage.setItem("aiorch.sidebar.mode", "expert"));
  await page.goto("/");
  const sidebar = page.getByRole("complementary", { name: "Barra laterale" });
  const sections = sidebar.getByRole("navigation", { name: "Sezioni" });
  for (const label of ["Nuova chat", "Dashboard", "Tavolo di lavoro", "Attività", "Routine", "Memoria", "Monitor", "Traccia"]) {
    await expect(sections.getByRole(label === "Nuova chat" ? "button" : "link", { name: label })).toBeVisible();
  }
  // I servizi collegati sono nelle impostazioni, non una voce a parte.
  await expect(sidebar.getByRole("link", { name: /Servizi collegati/ })).toHaveCount(0);
  // Allarga trascinando il bordo, poi torna alla larghezza iniziale con il doppio clic.
  const handle = sidebar.getByRole("separator", { name: "Larghezza della barra laterale" });
  const before = (await sidebar.boundingBox())!.width;
  const box = (await handle.boundingBox())!;
  await page.mouse.move(box.x + box.width / 2, box.y + 200);
  await page.mouse.down();
  await page.mouse.move(box.x + 80, box.y + 200, { steps: 5 });
  await page.mouse.up();
  expect((await sidebar.boundingBox())!.width).toBeGreaterThan(before + 40);
  await handle.dblclick();
  expect(Math.abs((await sidebar.boundingBox())!.width - before)).toBeLessThan(2);
  // Chiusa: solo icone; si riapre e lo stato resta dopo il ricaricamento.
  await sidebar.getByRole("button", { name: "Chiudi la barra laterale" }).click();
  expect((await sidebar.boundingBox())!.width).toBeLessThan(80);
  await expect(sidebar.getByRole("link", { name: "Traccia" })).toBeVisible();
  await page.reload();
  await expect(page.getByRole("button", { name: "Apri la barra laterale" })).toBeVisible();
  await page.getByRole("button", { name: "Apri la barra laterale" }).click();
  await expect(page.getByRole("button", { name: "Chiudi la barra laterale" })).toBeVisible();
  // Il titolo della conversazione aperta si vede in alto.
  const conversations = (await (await request.get("/api/conversations")).json()) as { id: string; title: string }[];
  test.skip(conversations.length === 0, "nessuna conversazione");
  await page.goto(`/?c=${conversations[0].id}`);
  await expect(page.getByTestId("chat-title")).toHaveText(conversations[0].title);
});

test("sidebar su ogni sezione: resta navigando e una conversazione riapre la chat", async ({ page, request }) => {
  // Routine e Traccia compaiono solo in modalità «Esperto».
  await page.addInitScript(() => window.localStorage.setItem("aiorch.sidebar.mode", "expert"));
  await page.goto("/");
  const sidebar = page.getByRole("complementary", { name: "Barra laterale" });
  const sections = sidebar.getByRole("navigation", { name: "Sezioni" });
  for (const [label, url] of [["Tavolo di lavoro", /\/team/], ["Attività", /\/activity$/], ["Monitor", /\/monitor$/], ["Traccia", /\/trace/]] as const) {
    await sections.getByRole("link", { name: label }).click();
    await expect(page).toHaveURL(url);
    await expect(sidebar).toBeVisible();
    await expect(sections.getByRole("link", { name: label })).toHaveAttribute("aria-current", "page");
  }
  // Impostazioni: una sola barra laterale, il loro menu, con «Indietro» al posto del logo.
  await sidebar.getByRole("link", { name: "Impostazioni" }).click();
  await expect(page).toHaveURL(/\/settings\/provider$/);
  await expect(page.getByRole("complementary")).toHaveCount(1);
  const menu = sidebar.getByRole("navigation", { name: "Sezioni delle impostazioni" });
  await expect(menu.getByRole("link", { name: "Provider di modelli" })).toHaveAttribute("aria-current", "page");
  await sidebar.getByRole("link", { name: "Indietro" }).click();
  await expect(page).toHaveURL(/\/$/);
  await expect(sections).toBeVisible();
  // Quante conversazioni deve mostrare la barra (quelle senza workspace): si aspetta che compaiano
  // invece di contarle subito, prima che l'elenco sia caricato.
  const listed = (await (await request.get("/api/conversations?no_workspace=true")).json()) as unknown[];
  test.skip(listed.length === 0, "nessuna conversazione");
  const first = sidebar.getByRole("navigation", { name: "Conversazioni" }).locator("button[title]").first();
  await expect(first).toBeVisible();
  const title = await first.getAttribute("title");
  await first.click();
  await expect(page).toHaveURL(/\/\?c=/);
  await expect(page.getByTestId("chat-title")).toHaveText(title ?? "");
});

test("chat: «Affida al tavolo» apre il dialogo con tavolo e richiesta (senza affidare)", async ({ page, request }) => {
  const conversations = (await (await request.get("/api/conversations")).json()) as { id: string }[];
  test.skip(conversations.length === 0, "nessuna conversazione");
  await page.goto(`/?c=${conversations[0].id}`);
  await page.getByRole("button", { name: "Affida al tavolo" }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog.getByRole("heading", { name: "Affida al tavolo" })).toBeVisible();
  await expect(dialog.getByRole("combobox", { name: "Tavolo" })).toBeVisible();
  await dialog.getByRole("button", { name: "Annulla" }).click();
  await expect(dialog).toHaveCount(0);
});

test("assistente proattivo: sezione nelle impostazioni, spento finché non lo accendi (senza salvare)", async ({ page, request }) => {
  await page.goto("/settings/assistente");
  await expect(page.getByRole("heading", { level: 1, name: "Assistente proattivo" })).toBeVisible();
  const toggle = page.getByRole("checkbox", { name: "Assistente proattivo attivo" });
  await expect(toggle).toBeVisible();
  const { settings } = (await (await request.get("/api/assistant/briefing")).json()) as { settings: { enabled: boolean } };
  await expect(toggle).toBeChecked({ checked: settings.enabled });
  await expect(page.getByRole("button", { name: "Prepara il briefing adesso" })).toBeVisible();
});

test("limiti e consumi: gerarchia, consumi per provider e soglie, anche nel Monitor (senza salvare)", async ({ page, request }) => {
  const report = (await (await request.get("/api/limits")).json()) as { task: { attempts: number }; providers: { slug: string }[] };
  await page.goto("/settings/limiti");
  await expect(page.getByRole("heading", { level: 1, name: "Limiti e consumi" })).toBeVisible();
  for (const level of ["Globale", "Lavoro (Run)", "Compito (Task)", "Esecuzione di un agente"]) {
    await expect(page.getByText(level, { exact: true })).toBeVisible();
  }
  await expect(page.getByText(new RegExp(`^${report.task.attempts} \\(primo avvio compreso`))).toBeVisible();
  await expect(page.getByText("Provider · consumi del mese")).toBeVisible();
  for (const provider of report.providers) {
    await expect(page.getByRole("textbox", { name: `Soglia in dollari per ${provider.slug}` })).toBeVisible();
  }
  await page.goto("/monitor");
  await expect(page.getByRole("heading", { level: 2, name: /Consumi per provider/ })).toBeVisible();
  await expect(page.getByRole("button", { name: "Salva le soglie" })).toHaveCount(0); // nel Monitor solo lettura
});

test("tavolo: il modello della revisione si sceglie nel dialogo del coordinatore (senza salvare)", async ({ page, request }) => {
  const teams = (await (await request.get("/api/teams")).json()) as { id: string; review_model?: string }[];
  test.skip(teams.length === 0, "nessun tavolo");
  await page.goto(`/team?team=${teams[0].id}`);
  await page.getByRole("button", { name: /Coordinatore/ }).first().click();
  const dialog = page.getByRole("dialog");
  const select = dialog.getByRole("combobox", { name: "Modello della revisione" });
  await expect(select).toBeVisible();
  const review = teams[0].review_model ?? "auto-diverso";
  await expect(select).toContainText(review === "auto-diverso" ? "Diverso dall'autore" : review === "agent" ? "Quello dell'agente" : review);
  await select.click();
  await expect(page.getByRole("option", { name: /Diverso dall'autore/ })).toHaveCount(1);
  await page.keyboard.press("Escape");
  await expect(dialog.getByText(/non legge il racconto dell.autore/)).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(dialog).toHaveCount(0);
});

test("chat: la priorità di un'attività si sceglie senza chiudere il riquadro (senza salvare)", async ({ page }) => {
  await page.goto("/");
  await page.locator("main header button").last().click();
  const priority = page.getByRole("combobox").filter({ hasText: "Normale" }).last();
  await priority.click();
  await page.getByRole("option", { name: "Alta" }).click();
  await expect(page.getByPlaceholder("Nuova attività…")).toBeVisible();
  await expect(page.getByRole("combobox").filter({ hasText: "Alta" }).last()).toBeVisible();
});

test("memoria: un ricordo nuovo si classifica globale o no (senza salvare)", async ({ page }) => {
  await page.goto("/memory");
  await page.getByRole("button", { name: "Aggiungi un ricordo" }).click();
  const scope = page.getByRole("combobox", { name: "Ambito" });
  await expect(scope).toContainText("Globale: vale ovunque"); // come prima, ma per scelta esplicita
  await scope.click();
  await page.getByRole("option", { name: "Solo fuori dai workspace" }).click(); // valore vuoto: è una voce come le altre
  await expect(scope).toContainText("Solo fuori dai workspace");
  await page.getByRole("button", { name: "Annulla" }).click();
});

test("tavolo: un lavoro mostra le barre di consumo rispetto ai limiti", async ({ page, request }) => {
  type Run = { id: string };
  const teams = (await (await request.get("/api/teams")).json()) as { id: string }[];
  let found: { team: string; run: string } | null = null;
  for (const team of teams) {
    const runs = (await (await request.get(`/api/teams/${team.id}/runs`)).json()) as Run[];
    for (const run of runs.slice(0, 10)) {
      const detail = (await (await request.get(`/api/teams/${team.id}/runs/${run.id}`)).json()) as { usage?: unknown };
      if (detail.usage) {
        found = { team: team.id, run: run.id };
        break;
      }
    }
    if (found) break;
  }
  test.skip(!found, "nessun lavoro con i consumi registrati (arrivano con i lavori dopo Q3)");
  await page.goto(`/team?team=${found!.team}&run=${found!.run}`);
  const bars = page.getByLabel("Consumi del lavoro");
  await expect(bars).toBeVisible();
  for (const label of ["Token", "Costo", "Tempo", "Compiti"]) await expect(bars.getByText(new RegExp(`^${label} `))).toBeVisible();
});

test("tavolo: registro sintetico dei passi, con i dettagli a richiesta (sola lettura)", async ({ page, request }) => {
  type Run = { id: string };
  const teams = (await (await request.get("/api/teams")).json()) as { id: string }[];
  let found: { team: string; run: string; agent: string } | null = null;
  for (const team of teams) {
    const runs = (await (await request.get(`/api/teams/${team.id}/runs`)).json()) as Run[];
    for (const run of runs.slice(0, 10)) {
      const detail = (await (await request.get(`/api/teams/${team.id}/runs/${run.id}`)).json()) as {
        tasks: { id: string; agent_name: string }[];
        steps: Record<string, { tool_calls?: unknown[] | null }[]>;
      };
      const task = detail.tasks.find((t) => (detail.steps[t.id] ?? []).some((m) => m.tool_calls?.length));
      if (task) {
        found = { team: team.id, run: run.id, agent: task.agent_name };
        break;
      }
    }
    if (found) break;
  }
  test.skip(!found, "nessun lavoro con passi di strumenti");
  await page.goto(`/team?team=${found!.team}&run=${found!.run}`);
  const card = page.getByLabel(`Compito di ${found!.agent}`).first();
  await expect(card.getByRole("button", { name: "Sintetico" })).toBeVisible();
  await expect(card.getByText(/\d+ passi$/)).toBeVisible();
  // Una riga per passo; aprendone una compaiono i dettagli.
  const row = card.locator("ol > li > button").first();
  await expect(row).toBeVisible();
  await card.getByRole("button", { name: "Dettagli" }).click();
  await expect(card.getByRole("button", { name: "Dettagli" })).toHaveAttribute("aria-pressed", "true");
  await expect(card.getByRole("button", { name: "Sintetico" })).toHaveAttribute("aria-pressed", "false");
});

test("tavolo: vista del flusso con corsie, compiti e striscia dei passi (sola lettura)", async ({ page, request }) => {
  type Run = { id: string };
  const teams = (await (await request.get("/api/teams")).json()) as { id: string }[];
  let found: { team: string; run: string; first: string; count: number } | null = null;
  for (const team of teams) {
    const runs = (await (await request.get(`/api/teams/${team.id}/runs`)).json()) as Run[];
    for (const run of runs.slice(0, 10)) {
      const detail = (await (await request.get(`/api/teams/${team.id}/runs/${run.id}`)).json()) as {
        tasks: { agent_name: string }[];
      };
      if (detail.tasks.length >= 2) {
        found = { team: team.id, run: run.id, first: detail.tasks[0].agent_name, count: detail.tasks.length };
        break;
      }
    }
    if (found) break;
  }
  test.skip(!found, "nessun lavoro con almeno due compiti");
  await page.goto(`/team?team=${found!.team}&run=${found!.run}`);
  const flow = page.getByLabel("Flusso del lavoro");
  await expect(flow).toBeVisible();
  await expect(flow.getByRole("button", { name: `Compito 1 di ${found!.first}` })).toBeVisible();
  await expect(flow.getByRole("button", { name: /^Compito \d+ di / })).toHaveCount(found!.count);
  // Un clic su un compito apre la sua scheda.
  await flow.getByRole("button", { name: `Compito 1 di ${found!.first}` }).click();
  await expect(page.getByLabel(`Compito di ${found!.first}`).first().getByRole("button", { name: "Sintetico" })).toBeVisible();
});

test("impostazioni: modelli consigliati dalla libreria di Ollama (senza installare)", async ({ page, request }) => {
  const library = (await (await request.get("/api/models/library")).json()) as { items: { tag: string | null; fits: boolean; installed: boolean }[]; error: string | null };
  test.skip(!library.items.length, `libreria non leggibile: ${library.error ?? "nessun modello"}`);
  await page.goto("/settings/auto");
  const section = page.getByLabel("Modelli consigliati");
  await expect(section).toBeVisible();
  await expect(section.getByRole("button", { name: "Aggiorna" })).toBeVisible();
  const installable = library.items.find((i) => i.fits && !i.installed && i.tag);
  if (installable) await expect(section.getByRole("button", { name: /^Installa \(/ }).first()).toBeVisible();
});

test("tavolo: nuovo agente con quelli di sistema e «Genera»; «Togli dal tavolo» separato da «Elimina» (senza salvare)", async ({ page, request }) => {
  const teams = (await (await request.get("/api/teams")).json()) as { id: string; agents: { name: string; seated?: boolean }[] }[];
  test.skip(teams.length === 0, "nessun tavolo");
  const team = teams[0];
  const missing = (await (await request.get(`/api/teams/${team.id}/agent-suggestions`)).json()) as { name: string }[];
  await page.goto(`/team?team=${team.id}`);
  await page.getByRole("button", { name: "Aggiungi un agente" }).first().click();
  const dialog = page.getByRole("dialog");
  await expect(dialog.getByRole("button", { name: /Genera/ })).toBeDisabled();
  for (const agent of missing) await expect(dialog.getByRole("button", { name: new RegExp(`^${agent.name}`) })).toBeVisible();
  if (missing.length) {
    await dialog.getByRole("button", { name: new RegExp(`^${missing[0].name}`) }).click();
    await expect(dialog.getByLabel("Nome", { exact: true })).toHaveValue(missing[0].name);
  }
  await page.keyboard.press("Escape");
  await expect(dialog).toHaveCount(0);
  // Un agente esistente: «Togli dal tavolo» (o «Rimetti») ed «Elimina» sono due azioni diverse.
  // Uno al tavolo: chi è a riposo sta nascosto dietro «Mostra anche gli altri».
  const seated = team.agents.find((agent) => agent.seated !== false) ?? team.agents[0];
  await page.getByRole("button", { name: new RegExp(`^${seated.name}\\b`) }).first().click();
  await expect(dialog.getByRole("button", { name: seated.seated === false ? /Rimetti al tavolo/ : /Togli dal tavolo/ })).toBeVisible();
  await dialog.getByRole("button", { name: "Elimina" }).click();
  await expect(page.getByText(/non si può annullare/)).toBeVisible();
  await page.getByRole("button", { name: "Annulla" }).click();
  await page.keyboard.press("Escape");
});

test("tavolo: mentre scrivi propone gli specialisti utili; la scala Auto ha il suo controllo (senza salvare)", async ({ page, request }) => {
  const health = (await (await request.get("/api/models/ladder-health")).json()) as { healthy: boolean; issues: string[] };
  expect(typeof health.healthy).toBe("boolean");
  const teams = (await (await request.get("/api/teams")).json()) as { id: string }[];
  test.skip(teams.length === 0, "nessun tavolo");
  const text = "Sistema il plugin WordPress: c'è un errore nel calcolo del totale";
  const expected = (await (await request.post(`/api/teams/${teams[0].id}/specialist-suggestions`, { data: { request: text } })).json()) as { name: string }[];
  await page.goto(`/team?team=${teams[0].id}`);
  if (!health.healthy) await expect(page.getByRole("status", { name: "Scala Auto da migliorare" })).toBeVisible();
  await page.getByPlaceholder(/Invia una richiesta al tavolo/).fill(text);
  const chips = page.getByLabel("Specialisti consigliati");
  if (expected.length) await expect(chips.getByRole("button", { name: new RegExp(expected[0].name) })).toBeVisible();
  else await expect(chips).toHaveCount(0);
  await page.getByPlaceholder(/Invia una richiesta al tavolo/).fill("");
});

test("provider: Groq e gli altri cloud pronti, con l'endpoint dei modelli (senza salvare)", async ({ page }) => {
  await page.goto("/settings");
  await expect(page.getByRole("heading", { level: 1, name: "Provider di modelli" })).toBeVisible();
  await page.getByRole("button", { name: "Aggiungi" }).first().click();
  const dialog = page.getByRole("dialog");
  for (const name of ["Groq", "Cerebras", "Mistral", "Anthropic", "vLLM"]) {
    await expect(dialog.getByRole("button", { name, exact: true })).toBeVisible();
  }
  await dialog.getByRole("button", { name: "Groq", exact: true }).click();
  await expect(dialog.getByLabel("Base URL")).toHaveValue("https://api.groq.com/openai/v1");
  await expect(dialog.getByText("GET https://api.groq.com/openai/v1/models")).toBeVisible();
  await dialog.getByLabel("Endpoint dei modelli (facoltativo)").fill("/openai/v1/models");
  await expect(dialog.getByText("GET https://api.groq.com/openai/v1/models")).toBeVisible();
  await page.keyboard.press("Escape");
});

test("modalità Auto: il motivo di un salto temporaneo non propone di cambiare la scala", async ({ page }) => {
  await page.addInitScript(() => window.localStorage.setItem("aiorch.sidebar.mode", "expert"));
  const ladder = ["@ollama/qwen3:8b", "@ollama/gemma3:12b"];
  const hint = "qwen3:8b è saltato fino alle 10:02: out of memory È temporaneo.";
  await page.route("**/api/models/ladder-health", (route) => route.fulfill({
    json: { healthy: false, changed: false, current: ladder, ladder, issues: [], hints: [hint] },
  }));
  await page.goto("/settings/auto");
  const advice = page.getByRole("status", { name: "Scala Auto da migliorare" });
  await expect(advice.getByText(hint)).toBeVisible();
  await expect(advice.getByRole("button", { name: "Applica la proposta" })).toHaveCount(0);
});

test("modalità Auto: «Ottimizza» propone l'ordine della scala nella lista (senza salvare)", async ({ page }) => {
  await page.addInitScript(() => window.localStorage.setItem("aiorch.sidebar.mode", "expert"));
  await page.goto("/settings/auto");
  await page.getByRole("button", { name: "Ottimizza" }).click();
  const proposal = page.getByLabel("Proposta di Ottimizza");
  await expect(proposal).toBeVisible();
  await expect(proposal.locator("li").first()).toBeVisible();
});

test("pannello File: non copre l'intestazione della chat e si allarga trascinando", async ({ page, request }) => {
  const workspaces = (await (await request.get("/api/workspaces")).json()) as { id: string }[];
  test.skip(workspaces.length === 0, "nessun workspace registrato");
  await page.addInitScript((id) => window.localStorage.setItem("aiorch.workspace", id), workspaces[0].id);
  await page.goto("/");
  await page.getByRole("button", { name: "File del progetto" }).click();
  const panel = page.getByRole("complementary", { name: "File del progetto" });
  await expect(panel).toBeVisible();
  const header = page.locator("main header");
  // Nessun controllo dell'intestazione esce dalla colonna della chat, anche con il pannello largo.
  const overflowing = async () => {
    const edge = (await panel.boundingBox())!.x;
    const boxes = await Promise.all((await header.getByRole("button").or(header.getByRole("combobox")).all()).map((c) => c.boundingBox()));
    return boxes.filter((b) => b && b.x + b.width > edge + 1).length;
  };
  expect(await overflowing()).toBe(0);
  const handle = page.getByRole("separator", { name: "Larghezza del pannello File" });
  const before = (await panel.boundingBox())!.width;
  const box = (await handle.boundingBox())!;
  await page.mouse.move(box.x + box.width / 2, box.y + 200);
  await page.mouse.down();
  await page.mouse.move(box.x - 600, box.y + 200, { steps: 5 });
  await page.mouse.up();
  expect((await panel.boundingBox())!.width).toBeGreaterThanOrEqual(before - 1);
  expect(await overflowing()).toBe(0);
  await handle.focus();
  for (let i = 0; i < 8; i++) await page.keyboard.press("ArrowRight");
  expect((await panel.boundingBox())!.width).toBeLessThan(before + 1);
  await handle.dblclick();
  expect(Math.abs((await panel.boundingBox())!.width - before)).toBeLessThan(2);
});

test("modifiche applicate da sole: si accendono con la conferma e si annullano insieme", async ({ page, request }) => {
  const [workspace] = (await (await request.get("/api/workspaces")).json()) as { id: string; auto_apply?: boolean }[];
  test.skip(!workspace || !!workspace.auto_apply, "serve un workspace con l'opzione spenta");
  // Chat finta: l'app vera non ne ha una con modifiche applicate.
  const id = "11111111-1111-4111-8111-111111111111";
  const at = "2026-01-01T10:00:00Z";
  const base = { tool_calls: null, tool_name: null, tool_call_id: null, attachment_ids: null, model: null, tokens_in: null, tokens_out: null, duration_ms: null, created_at: at };
  const proposals = ["a", "b"].map((n, i) => ({
    id: `22222222-2222-4222-8222-22222222222${i}`, workspace_id: workspace.id, conversation_id: id, path: `src/${n}.py`, kind: "edit",
    explanation: "", diff: "", status: "applied", created_at: at, decided_at: at, revertible: true,
  }));
  await page.route(`**/api/conversations/${id}`, (route) => route.fulfill({ json: {
    id, workspace_id: workspace.id, title: "Prova", model: "auto", created_at: at, updated_at: at, attachments: [],
    messages: [
      { ...base, id: "m1", role: "user", content: "Correggi il totale" },
      { ...base, id: "m2", role: "assistant", content: "Ho corretto il totale.", meta: { auto_applied: proposals.map((p) => p.id) } },
    ],
  } }));
  await page.route(`**/api/proposals?conversation_id=${id}`, (route) => route.fulfill({ json: proposals }));
  let asked: string[] = [];
  await page.route("**/api/proposals/revert", (route) => {
    asked = (route.request().postDataJSON() as { proposal_ids: string[] }).proposal_ids;
    return route.fulfill({ json: proposals.map((p) => ({ ...p, status: "reverted" })) });
  });
  await page.goto(`/?c=${id}`);
  await expect(page.getByText("Modifiche applicate da sole in 2 file: i test passano.")).toBeVisible();
  if (process.env.E2E_SHOTS) await page.screenshot({ path: `${process.env.E2E_SHOTS}/applicate.png` });
  await page.getByRole("button", { name: "Annulla tutto" }).click();
  await expect(page.getByText("Modifiche in 2 file annullate.")).toBeVisible();
  expect(asked).toEqual(proposals.map((p) => p.id));

  // Accenderla chiede conferma: «Annulla» lascia tutto com'era.
  const toggle = page.locator("main header").getByRole("button", { name: "Applica da sé le modifiche se i test passano" });
  await expect(toggle).toHaveAttribute("aria-pressed", "false");
  await toggle.click();
  await expect(page.getByRole("dialog").getByText("Applicare le modifiche da sole?")).toBeVisible();
  if (process.env.E2E_SHOTS) await page.screenshot({ path: `${process.env.E2E_SHOTS}/conferma.png` });
  await page.getByRole("dialog").getByRole("button", { name: "Annulla" }).click();
  await expect(toggle).toHaveAttribute("aria-pressed", "false");
});

test("impostazioni: la shell nella sandbox è un'opzione, spenta di serie (senza salvare)", async ({ page, request }) => {
  const saved = (await (await request.get("/api/settings/commands")).json()) as { sandbox: boolean; sandbox_shell: boolean };
  await page.goto("/settings/comandi");
  const shell = page.getByRole("checkbox", { name: /Permetti una shell nella sandbox/ });
  await expect(shell).toBeVisible();
  expect(await shell.isChecked()).toBe(saved.sandbox_shell);
  if (process.env.E2E_SHOTS) await shell.scrollIntoViewIfNeeded().then(() => page.screenshot({ path: `${process.env.E2E_SHOTS}/shell.png` }));
  await page.getByRole("checkbox", { name: /Esegui nella sandbox Docker/ }).uncheck();
  await expect(shell).toBeDisabled();
});
