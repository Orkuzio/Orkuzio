"use strict";
// Raccoglie in desktop/stage/ ciò che l'app installata si porta dietro. L'interfaccia si compila
// in .next-desktop, così non si tocca quella dell'installazione dal repository.

const { execFileSync } = require("node:child_process");
const fs = require("node:fs");
const path = require("node:path");

const repo = path.join(__dirname, "..", "..");
const stage = path.join(__dirname, "..", "stage");
const frontend = path.join(repo, "frontend");

const copy = (from, to) =>
  fs.cpSync(from, to, {
    recursive: true,
    dereference: true,
    filter: (source) => path.basename(source) !== "__pycache__",
  });

fs.rmSync(stage, { recursive: true, force: true });
for (const name of ["app", "migrations", "alembic.ini", "pyproject.toml", "uv.lock", ".python-version"]) {
  copy(path.join(repo, "backend", name), path.join(stage, "backend", name));
}
const LICENSES = ["LICENSE", "NOTICE", "TRADEMARKS.md", "THIRD_PARTY.md"];
for (const name of ["skills", "evals", "compose.yaml", ...LICENSES]) copy(path.join(repo, name), path.join(stage, name));

// next build riscrive questi file quando cambia la cartella di uscita: si rimettono com'erano.
const rewritten = ["tsconfig.json", "next-env.d.ts"]
  .map((name) => path.join(frontend, name))
  .filter((file) => fs.existsSync(file))
  .map((file) => [file, fs.readFileSync(file)]);
try {
  execFileSync(process.execPath, [path.join(frontend, "node_modules", "next", "dist", "bin", "next"), "build"], {
    cwd: frontend,
    stdio: "inherit",
    env: { ...process.env, AIORCH_DESKTOP_BUILD: "1" },
  });
} finally {
  for (const [file, content] of rewritten) fs.writeFileSync(file, content);
}

const built = path.join(frontend, ".next-desktop");
copy(path.join(built, "standalone"), path.join(stage, "frontend"));
copy(path.join(built, "static"), path.join(stage, "frontend", ".next-desktop", "static"));
if (fs.existsSync(path.join(frontend, "public"))) copy(path.join(frontend, "public"), path.join(stage, "frontend", "public"));
// La compilazione standalone può portarsi dietro i file .env: nel pacchetto non ci devono stare.
for (const name of fs.readdirSync(path.join(stage, "frontend"))) {
  if (name.startsWith(".env")) fs.rmSync(path.join(stage, "frontend", name));
}
if (!fs.existsSync(path.join(stage, "frontend", "server.js"))) {
  throw new Error("La compilazione non ha prodotto frontend/server.js");
}
console.log(`Pronto in ${stage}`);
