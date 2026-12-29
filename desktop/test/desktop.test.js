"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const net = require("node:net");
const os = require("node:os");
const path = require("node:path");
const { test } = require("node:test");

const { checkRequirements, missingRequired } = require("../src/requirements");
const { notes } = require("../scripts/notes");
const { createUpdater } = require("../src/updater");
const { Stack, backendEnv, dataFolder, portFree, settings, venvPython, withToolPath } = require("../src/stack");

const fake = (missing) => ({
  run: async ([file, first]) => !missing.includes(first === "compose" ? "compose" : file),
  probe: async () => !missing.includes("ollama"),
});

test("tutto presente: niente da installare", async () => {
  const results = await checkRequirements(fake([]));
  assert.deepEqual(missingRequired(results), []);
});

test("senza Docker si chiede solo Docker, non anche di avviarlo", async () => {
  const results = await checkRequirements({ ...fake(["docker"]), platform: "linux" });
  assert.deepEqual(missingRequired(results).map((item) => item.id), ["docker"]);
  assert.match(missingRequired(results)[0].url, /docs\.docker\.com/);
});

test("le istruzioni seguono il sistema, Ollama è facoltativo", async () => {
  const results = await checkRequirements({ ...fake(["uv", "ollama"]), platform: "win32" });
  assert.deepEqual(missingRequired(results).map((item) => item.id), ["uv"]);
  assert.match(results.find((item) => item.id === "uv").command, /winget/);
  assert.equal(results.find((item) => item.id === "ollama").required, false);
});

test("l'app desktop non usa database e chiavi dell'installazione dal repository", () => {
  const env = backendEnv({}, "/dati", settings({}));
  assert.match(env.AIORCH_DATABASE_URL, /:5462\//);
  assert.equal(env.AIORCH_DATA_DIR, path.join("/dati", "data"));
  assert.equal(settings({}).project, "aiorch-desktop");
});

test("percorsi e PATH secondo il sistema", () => {
  assert.ok(venvPython("d", "win32").endsWith("python.exe"));
  assert.ok(venvPython("d", "linux").endsWith(path.join("bin", "python")));
  assert.ok(withToolPath({ PATH: "/usr/bin" }, "linux", "/home/x").PATH.includes("/home/x/.local/bin"));
  // Su Windows la chiave può chiamarsi «Path», e uv appena installato va trovato lo stesso.
  const windows = withToolPath({ Path: "C:\\a" }, "win32", "C:\\Users\\x");
  assert.ok(windows.Path.startsWith("C:\\a;"));
  assert.ok(windows.Path.includes("C:\\Users\\x\\.local\\bin"));
  assert.ok(windows.Path.includes("WinGet"));
});

test("una porta occupata si riconosce", async () => {
  const server = net.createServer();
  await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
  assert.equal(await portFree(server.address().port), false);
  server.close();
});

test("un secondo arresto non interrompe lo stop dei container", { skip: process.platform === "win32" }, async () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "aiorch-"));
  const done = path.join(dir, "fermati");
  fs.writeFileSync(path.join(dir, "docker"), `#!/bin/sh\n/bin/sleep 1\n: > "${done}"\n`, { mode: 0o755 });
  const stack = new Stack({ root: dir, dataDir: dir, env: { PATH: dir } });
  stack.composed = true;
  const first = stack.stop();
  await new Promise((resolve) => setTimeout(resolve, 300));
  await stack.stop();
  // Chi chiama per secondo aspetta la fine: solo dopo l'app può uscire.
  assert.ok(fs.existsSync(done));
  await first;
  fs.rmSync(dir, { recursive: true, force: true });
});

test("un server che si chiude all'avvio mostra le ultime righe del registro", async () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "aiorch-"));
  const stack = new Stack({ root: dir, dataDir: dir });
  const args = ["-e", "console.error('porta negata'); process.exit(1)"];
  await assert.rejects(
    stack.serve("backend", process.execPath, args, { cwd: dir }, "http://127.0.0.1:1/health/live"),
    /si è chiuso durante l'avvio[\s\S]*porta negata/,
  );
  fs.rmSync(dir, { recursive: true, force: true });
});

test("chi aveva l'app col vecchio nome tiene la sua cartella dei dati", () => {
  const appData = fs.mkdtempSync(path.join(os.tmpdir(), "orkuzio-"));
  try {
    assert.equal(dataFolder(appData), path.join(appData, "ORKUZIO"));
    fs.mkdirSync(path.join(appData, "AI Orchestrator"));
    assert.equal(dataFolder(appData), path.join(appData, "AI Orchestrator"));
  } finally {
    fs.rmSync(appData, { recursive: true });
  }
});

test("i testi della finestra di avvio hanno la traduzione inglese", () => {
  const read = (name) => fs.readFileSync(path.join(__dirname, "..", "src", name), "utf8");
  const page = read("status.html");
  const texts = [
    ...[...read("stack.js").matchAll(/onStep\("([^"]+)"\)/g)],
    ...[...read("requirements.js").matchAll(/help: "([^"]+)"/g)],
    ...[...read("main.js").matchAll(/step: "([^"]+)"/g)],
  ].map((match) => match[1]);
  assert.ok(texts.length > 12);
  for (const text of texts) assert.ok(page.includes(`"${text}": "`), text);
});

function fakeUpdater(over = {}) {
  const calls = [];
  return {
    calls,
    on() {},
    checkForUpdates: async () => (calls.push("check"), { isUpdateAvailable: true }),
    downloadUpdate: async () => void calls.push("download"),
    quitAndInstall: (...args) => void calls.push(["install", ...args]),
    ...over,
  };
}

test("aggiornamento: scarica, ferma i servizi e solo dopo installa", async () => {
  const updater = fakeUpdater();
  const phases = [];
  const flow = createUpdater({ updater, stop: async () => void updater.calls.push("stop"), onChange: (s) => phases.push(s.phase) });
  assert.equal(updater.autoDownload, false); // niente senza un clic
  await Promise.all([flow.update(), flow.update()]); // il doppio clic non lo ripete
  assert.deepEqual(updater.calls, ["check", "download", "stop", ["install", true, true]]);
  assert.deepEqual(phases, ["checking", "downloading", "installing"]);
});

test("aggiornamento non riuscito: i servizi restano accesi e si può riprovare", async () => {
  let stops = 0;
  const updater = fakeUpdater({ downloadUpdate: async () => Promise.reject(new Error("rete")) });
  const flow = createUpdater({ updater, stop: async () => void (stops += 1) });
  await flow.update();
  assert.deepEqual([flow.state(), stops], [{ phase: "error", error: "download" }, 0]);
  await flow.update();
  assert.equal(updater.calls.length, 2);
});

test("copia dei dati: solo a una versione nuova su dati esistenti, e se fallisce ci si ferma", async () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "orkuzio-"));
  const stack = new Stack({ root: "/app", dataDir: dir, version: "0.4.0" });
  let ran = [];
  stack.run = async (_name, _file, args) => {
    ran.push(args.includes("pg_dump") ? "dump" : args.includes("cp") ? "cp" : "rm");
    if (args.includes("cp")) fs.writeFileSync(args.at(-1), "copia");
  };
  stack.existing = false;
  await stack.backup();
  assert.deepEqual(ran, []); // installazione nuova
  stack.existing = true;
  await stack.backup();
  assert.deepEqual(ran, ["dump", "cp", "rm"]);
  for (let i = 0; i < 4; i += 1) fs.writeFileSync(path.join(dir, "backups", `before-0.0.${i}-x.dump`), "");
  await stack.backup();
  assert.equal(fs.readdirSync(path.join(dir, "backups")).length, 3);
  stack.run = async () => Promise.reject(new Error("disco pieno"));
  await assert.rejects(stack.backup(), /disco pieno/);
  fs.writeFileSync(path.join(dir, "version.txt"), "0.4.0");
  await stack.backup(); // stessa versione: niente
  fs.rmSync(dir, { recursive: true });
});

test("novità: quelle della versione chiesta, e ci sono per quella attuale", () => {
  const text = "# C\n\n## 1.1.0\n\n- b\n\n## 1.0.0 (2026)\n\n- a\n";
  assert.equal(notes(text, "1.1.0"), "- b");
  assert.equal(notes(text, "1.0.0"), "- a");
  assert.equal(notes(text, "1.0"), "");
  const root = path.join(__dirname, "..", "..");
  assert.ok(notes(fs.readFileSync(path.join(root, "CHANGELOG.md"), "utf8"), require("../package.json").version));
});
