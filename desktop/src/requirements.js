"use strict";
// Controllo dei requisiti: cosa serve sul computer e, se manca, come installarlo. Niente Electron
// qui dentro, così si prova con `npm test`.

const { execFile } = require("node:child_process");

// Per ogni requisito: cosa fare (`help`), il comando da copiare e la pagina da cui scaricarlo.
const UV_PAGE = "https://docs.astral.sh/uv/getting-started/installation/";
const DOCKER_WINDOWS = "https://docs.docker.com/desktop/setup/install/windows-install/";
const OLLAMA = { help: "Serve solo per usare modelli su questo computer: su un nodo host no.", url: "https://ollama.com/download" };

const HELP = {
  docker: {
    linux: { help: "Installa Docker Engine seguendo la pagina.", url: "https://docs.docker.com/engine/install/" },
    win32: {
      help: "Installa Docker Desktop, riavvia il computer se lo chiede e aprilo una volta.",
      command: "winget install --id Docker.DockerDesktop -e --source winget",
      url: DOCKER_WINDOWS,
    },
  },
  dockerRunning: {
    linux: {
      help: "Avvia il servizio e aggiungi il tuo utente al gruppo docker, poi esci e rientra.",
      command: "sudo systemctl start docker && sudo usermod -aG docker $USER",
    },
    win32: { help: "Apri Docker Desktop dal menu Start e aspetta che risulti avviato, poi premi «Riprova»." },
  },
  compose: {
    linux: { help: "Installa il plugin Compose.", url: "https://docs.docker.com/compose/install/linux/" },
    win32: { help: "È incluso in Docker Desktop: aggiornalo.", url: DOCKER_WINDOWS },
  },
  uv: {
    linux: { help: "Scarica e gestisce Python: Python non va installato.", command: "curl -LsSf https://astral.sh/uv/install.sh | sh", url: UV_PAGE },
    win32: { help: "Scarica e gestisce Python: Python non va installato.", command: "winget install --id astral-sh.uv -e --source winget", url: UV_PAGE },
  },
  git: {
    linux: { help: "Installa git con il gestore dei pacchetti.", command: "sudo apt install git" },
    win32: { help: "Installa Git per Windows.", command: "winget install --id Git.Git -e --source winget", url: "https://git-scm.com/downloads/win" },
  },
  ollama: { linux: OLLAMA, win32: OLLAMA },
};

const CHECKS = [
  { id: "docker", name: "Docker", required: true, command: ["docker", "--version"] },
  {
    id: "dockerRunning",
    name: "Docker avviato",
    required: true,
    needs: "docker",
    command: ["docker", "info", "--format", "{{.ServerVersion}}"],
  },
  { id: "compose", name: "Docker Compose", required: true, needs: "docker", command: ["docker", "compose", "version"] },
  { id: "uv", name: "uv (Python)", required: true, command: ["uv", "--version"] },
  { id: "git", name: "Git", required: true, command: ["git", "--version"] },
  { id: "ollama", name: "Ollama (modelli locali)", required: false, url: "http://127.0.0.1:11434/api/version" },
];

function runCommand([file, ...args], env) {
  return new Promise((resolve) => {
    execFile(file, args, { env, timeout: 20_000, windowsHide: true }, (error) => resolve(!error));
  });
}

async function reachable(url) {
  try {
    return (await fetch(url, { signal: AbortSignal.timeout(3_000) })).ok;
  } catch {
    return false;
  }
}

async function checkRequirements({ env = process.env, platform = process.platform, run = runCommand, probe = reachable } = {}) {
  const results = [];
  const found = new Map();
  for (const check of CHECKS) {
    // Senza Docker non ha senso dire anche che «non è avviato».
    if (check.needs && !found.get(check.needs)) continue;
    const ok = check.url ? await probe(check.url) : await run(check.command, env);
    found.set(check.id, ok);
    results.push({
      platform,
      id: check.id,
      name: check.name,
      required: check.required,
      ok,
      ...(ok ? { help: "" } : HELP[check.id][platform === "win32" ? "win32" : "linux"]),
    });
  }
  return results;
}

const missingRequired = (results) => results.filter((item) => item.required && !item.ok);

module.exports = { checkRequirements, missingRequired };
