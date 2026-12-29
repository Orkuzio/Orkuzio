"use strict";
// Avvio e arresto dei servizi: Postgres e Qdrant in Docker, backend con uv, interfaccia con il
// Node di Electron. Tutto ascolta solo su questo computer. Niente Electron qui dentro.

const { spawn, spawnSync } = require("node:child_process");
const fs = require("node:fs");
const net = require("node:net");
const os = require("node:os");
const path = require("node:path");

const HOST = "127.0.0.1";
const PYTHON = "3.12";

/** Porte e nome del progetto Docker. Postgres e Qdrant non usano le porte dell'installazione dal
 * repository, così le due non si mescolano (database e chiave di cifratura stanno insieme). */
function settings(env = process.env) {
  return {
    api: Number(env.AIORCH_DESKTOP_API_PORT ?? 8010),
    ui: Number(env.AIORCH_DESKTOP_UI_PORT ?? 3010),
    postgres: Number(env.AIORCH_DESKTOP_PG_PORT ?? 5462),
    qdrant: Number(env.AIORCH_DESKTOP_QDRANT_PORT ?? 6343),
    project: env.AIORCH_DESKTOP_PROJECT ?? "aiorch-desktop",
  };
}

/** Un'app aperta dal menu non ha il PATH del terminale, e su Windows non vede i programmi
 * installati dopo il suo avvio: si aggiungono i posti in cui finiscono di solito. */
function withToolPath(env, platform = process.platform, home = os.homedir()) {
  if (platform === "win32") {
    // Nella copia la variabile si chiama «Path»: la chiave si cerca senza badare alle maiuscole.
    const key = Object.keys(env).find((name) => name.toUpperCase() === "PATH") ?? "Path";
    const local = env.LOCALAPPDATA ?? path.win32.join(home, "AppData", "Local");
    const programs = env.ProgramFiles ?? "C:\\Program Files";
    const extra = [
      path.win32.join(home, ".local", "bin"),
      path.win32.join(local, "Microsoft", "WinGet", "Links"),
      path.win32.join(programs, "Git", "cmd"),
      path.win32.join(programs, "Docker", "Docker", "resources", "bin"),
    ];
    const parts = (env[key] ?? "").split(";").filter(Boolean);
    return { ...env, [key]: [...parts, ...extra.filter((dir) => !parts.includes(dir))].join(";") };
  }
  const extra = [path.posix.join(home, ".local/bin"), path.posix.join(home, ".cargo/bin"), "/usr/local/bin"];
  const parts = (env.PATH ?? "").split(":").filter(Boolean);
  return { ...env, PATH: [...parts, ...extra.filter((dir) => !parts.includes(dir))].join(":") };
}

/** Cartella dei dati. L'app si chiamava «AI Orchestrator»: chi ha già quella cartella la tiene,
 *  altrimenti dopo l'aggiornamento ripartirebbe senza dati né chiave di cifratura. */
function dataFolder(appData) {
  const previous = path.join(appData, "AI Orchestrator");
  return fs.existsSync(previous) ? previous : path.join(appData, "ORKUZIO");
}

function backendEnv(base, dataDir, ports) {
  return {
    ...base,
    AIORCH_DATA_DIR: path.join(dataDir, "data"),
    AIORCH_DATABASE_URL: `postgresql+asyncpg://aiorch:aiorch-dev@${HOST}:${ports.postgres}/aiorch`,
    AIORCH_QDRANT_URL: `http://${HOST}:${ports.qdrant}`,
    AIORCH_CORS_ORIGINS: JSON.stringify([`http://localhost:${ports.ui}`, `http://${HOST}:${ports.ui}`]),
    POSTGRES_USER: "aiorch",
    POSTGRES_PASSWORD: "aiorch-dev",
    POSTGRES_DB: "aiorch",
    POSTGRES_PORT: String(ports.postgres),
    QDRANT_PORT: String(ports.qdrant),
    UV_PROJECT_ENVIRONMENT: path.join(dataDir, "venv"),
    // Su Windows i file si leggerebbero nella codifica di sistema; le risorse sono di sola lettura.
    PYTHONUTF8: "1",
    PYTHONDONTWRITEBYTECODE: "1",
  };
}

function venvPython(dataDir, platform = process.platform) {
  const venv = path.join(dataDir, "venv");
  return platform === "win32" ? path.join(venv, "Scripts", "python.exe") : path.join(venv, "bin", "python");
}

function portFree(port) {
  return new Promise((resolve) => {
    const server = net.createServer();
    server.once("error", () => resolve(false));
    server.listen(port, HOST, () => server.close(() => resolve(true)));
  });
}

async function answers(url) {
  try {
    return (await fetch(url, { signal: AbortSignal.timeout(2_000) })).ok;
  } catch {
    return false;
  }
}

/** I servizi sono già attivi (avviati da systemd o a mano)? */
async function alreadyRunning(ports) {
  return (await answers(`http://${HOST}:${ports.api}/health/live`)) && (await answers(`http://${HOST}:${ports.ui}/`));
}

/** Le ultime righe di un registro, da mostrare nell'errore. */
function logTail(file, lines = 12) {
  try {
    return fs.readFileSync(file, "utf8").trimEnd().split(/\r?\n/).slice(-lines).join("\n");
  } catch {
    return "";
  }
}

function killTree(child, platform = process.platform) {
  if (child.exitCode !== null || child.signalCode !== null) return;
  if (platform === "win32") {
    spawnSync("taskkill", ["/T", "/F", "/PID", String(child.pid)], { windowsHide: true });
    return;
  }
  try {
    process.kill(-child.pid, "SIGTERM");
  } catch {
    // già chiuso
  }
}

class Stack {
  /** `root`: cartella con backend/, frontend/ e compose.yaml; `dataDir`: dove si può scrivere. */
  constructor({ root, dataDir, version = "", env = process.env, execPath = process.execPath, onStep = () => {} }) {
    this.root = root;
    this.dataDir = dataDir;
    this.version = version;
    this.ports = settings(env);
    this.env = { ...backendEnv(withToolPath(env), dataDir, this.ports), AIORCH_APP_VERSION: version, AIORCH_INSTALL_KIND: "desktop" };
    this.execPath = execPath;
    this.onStep = onStep;
    this.children = [];
    this.composed = false;
    this.stopping = false;
  }

  get url() {
    return `http://${HOST}:${this.ports.ui}/`;
  }

  logFile(name) {
    const dir = path.join(this.dataDir, "logs");
    fs.mkdirSync(dir, { recursive: true });
    return path.join(dir, `${name}.log`);
  }

  spawn(name, file, args, { cwd, env = this.env } = {}) {
    const log = fs.openSync(this.logFile(name), "a");
    const child = spawn(file, args, {
      cwd,
      env,
      stdio: ["ignore", log, log],
      detached: process.platform !== "win32", // un gruppo di processi da chiudere tutto insieme
      windowsHide: true,
    });
    fs.closeSync(log);
    return child;
  }

  failure(name, what) {
    const file = this.logFile(name);
    return new Error(`«${name}» ${what}. Dettagli in ${file}\n\n${logTail(file)}`.trimEnd());
  }

  /** Un comando che deve finire bene prima di andare avanti. */
  run(name, file, args, options) {
    return new Promise((resolve, reject) => {
      const child = this.spawn(name, file, args, options);
      this.children.push(child);
      child.once("error", reject);
      child.once("exit", (code) => {
        this.children = this.children.filter((other) => other !== child);
        if (code === 0) resolve();
        else reject(this.failure(name, `non riuscito (codice ${code})`));
      });
    });
  }

  composeArgs(...args) {
    return ["compose", "-p", this.ports.project, "-f", path.join(this.root, "compose.yaml"), ...args];
  }

  async serve(name, file, args, options, url) {
    const child = this.spawn(name, file, args, options);
    this.children.push(child);
    let failed = false;
    child.once("error", () => (failed = true));
    child.once("exit", () => (failed = true));
    const deadline = Date.now() + 180_000;
    while (Date.now() < deadline) {
      if (failed || this.stopping) break;
      if (await answers(url)) return;
      await new Promise((resolve) => setTimeout(resolve, 500));
    }
    throw this.failure(name, failed ? "si è chiuso durante l'avvio" : "non risponde");
  }

  /** Prima che una versione nuova cambi il database, se ne salva una copia (le ultime tre). Vale
   * anche per chi aggiorna a mano. Se la copia non riesce ci si ferma, col database com'era. */
  async backup() {
    const seen = path.join(this.dataDir, "version.txt");
    const previous = fs.existsSync(seen) ? fs.readFileSync(seen, "utf8").trim() : "";
    if (previous === this.version) return;
    const inside = "/tmp/orkuzio.dump";
    const db = (...args) => this.run("backup", "docker", this.composeArgs(...args));
    // Un'installazione nuova non ha ancora niente da salvare: l'ambiente Python si crea dopo.
    if (this.existing) {
      this.onStep("Salvo una copia dei dati prima di aggiornare…");
      const dir = path.join(this.dataDir, "backups");
      fs.mkdirSync(dir, { recursive: true, mode: 0o700 });
      const stamp = new Date().toISOString().slice(0, 19).replace(/[-:]/g, "").replace("T", "-");
      const file = path.join(dir, `before-${this.version}-${stamp}.dump`);
      await db("exec", "-T", "postgres", "pg_dump", "-U", "aiorch", "-d", "aiorch", "--no-owner", "-Fc", "-f", inside);
      await db("cp", `postgres:${inside}`, file);
      await db("exec", "-T", "postgres", "rm", "-f", inside);
      const copies = fs.readdirSync(dir).filter((name) => /^before-.*\.dump$/.test(name));
      const byAge = copies.map((name) => path.join(dir, name)).sort((a, b) => fs.statSync(b).mtimeMs - fs.statSync(a).mtimeMs);
      for (const old of byAge.slice(3)) fs.rmSync(old);
    }
  }

  async start() {
    this.stopping = false;
    this.stopped = null;
    for (const port of [this.ports.api, this.ports.ui]) {
      if (!(await portFree(port))) throw new Error(`La porta ${port} è occupata da un altro programma.`);
    }
    const backend = path.join(this.root, "backend");
    const python = venvPython(this.dataDir);
    fs.mkdirSync(path.join(this.dataDir, "data"), { recursive: true });

    this.existing = fs.existsSync(python);
    this.onStep("Avvio database e indice (la prima volta Docker scarica le immagini)…");
    this.composed = true;
    await this.run("docker", "docker", this.composeArgs("up", "-d", "--wait"));
    this.onStep("Preparo l'ambiente Python (la prima volta richiede qualche minuto)…");
    // La versione di Python è fissata: uv sceglierebbe la più nuova, per cui alcune librerie
    // (onnxruntime) non hanno ancora i pacchetti pronti. Un ambiente di un'altra versione si rifà.
    await this.run("uv", "uv", ["sync", "--frozen", "--no-dev", "--python", PYTHON, "--project", backend]);
    // Il modello della dettatura sta su questo computer (l'audio non esce): si scarica la prima
    // volta. Senza rete l'app parte lo stesso, solo senza dettatura (si riprova al prossimo avvio).
    this.onStep("Preparo la dettatura (la prima volta scarica il modello, circa 460 MB)…");
    await this.run("whisper", python, ["-m", "app.services.transcription"], { cwd: backend }).catch(() => {});
    await this.backup();
    this.onStep("Aggiorno il database…");
    await this.run("migrazioni", python, ["-m", "alembic", "upgrade", "head"], { cwd: backend });
    fs.writeFileSync(path.join(this.dataDir, "version.txt"), this.version);
    this.onStep("Avvio il server…");
    await this.serve(
      "backend",
      python,
      ["-m", "uvicorn", "app.main:app", "--host", HOST, "--port", String(this.ports.api), "--no-access-log"],
      { cwd: backend },
      `http://${HOST}:${this.ports.api}/health/live`,
    );
    this.onStep("Avvio l'interfaccia…");
    await this.serve(
      "frontend",
      this.execPath,
      [path.join(this.root, "frontend", "server.js")],
      {
        cwd: path.join(this.root, "frontend"),
        env: {
          ...this.env,
          ELECTRON_RUN_AS_NODE: "1",
          NODE_ENV: "production",
          HOSTNAME: HOST,
          PORT: String(this.ports.ui),
          BACKEND_URL: `http://${HOST}:${this.ports.api}`,
          BACKEND_API_TOKEN: this.env.AIORCH_API_TOKEN ?? "",
        },
      },
      this.url,
    );
  }

  /** Chiude interfaccia e backend, poi ferma i container (i dati restano). Le chiamate successive
   * aspettano lo stesso arresto: un secondo giro chiuderebbe il `compose stop` del primo. */
  stop() {
    this.stopped ??= this.shutdown();
    return this.stopped;
  }

  async shutdown() {
    this.stopping = true;
    const running = this.children.splice(0).reverse();
    await Promise.all(
      running.map(
        (child) =>
          new Promise((resolve) => {
            if (child.exitCode !== null || child.signalCode !== null) return resolve();
            const force = setTimeout(() => {
              if (process.platform !== "win32") {
                try {
                  process.kill(-child.pid, "SIGKILL");
                } catch {
                  // già chiuso
                }
              }
              resolve();
            }, 15_000);
            child.once("exit", () => {
              clearTimeout(force);
              resolve();
            });
            killTree(child);
          }),
      ),
    );
    if (this.composed) {
      this.composed = false;
      await this.run("docker", "docker", this.composeArgs("stop")).catch(() => {});
    }
  }
}

module.exports = { Stack, alreadyRunning, backendEnv, dataFolder, logTail, portFree, settings, venvPython, withToolPath };
