"""Sandbox per i comandi degli agenti: container Docker isolato su una copia del workspace.

- **Copia:** i file del workspace (rispettando .gitignore) vanno in `data/sandboxes/<id>/work`,
  con sopra le modifiche proposte e non ancora approvate: i test verificano il fix senza
  toccare i tuoi file.
- **Dipendenze:** installate una volta (con la rete) in una cartella a parte, riusata finché
  lockfile e manifest non cambiano (`node_modules`, `.venv`).
- **Esecuzione:** `docker run` senza rete, con il tuo utente, senza capability, con limiti di
  CPU, memoria e processi e un tempo massimo. Il filesystem del container è in sola lettura.
  Niente socket Docker dentro il container.
"""

import asyncio
import hashlib
import itertools
import os
import re
import secrets
import shutil
import subprocess
import time
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path

from app.config import get_settings
from app.tools.process import run_limited
from app.workspace import files

RUN_TIMEOUT_S = 300
INSTALL_TIMEOUT_S = 900
OUTPUT_CHARS = 12_000
LIMITS = ["--cpus", "2", "--memory", "3g", "--pids-limit", "512"]


@dataclass(frozen=True)
class Stack:
    """Come far girare un tipo di progetto: immagine, installazione, cartelle delle dipendenze."""

    name: str
    image: str
    install: list[str] = field(default_factory=list)
    # Cartelle delle dipendenze (relative alla root): montate dalla cache, non copiate.
    deps: tuple[str, ...] = ()
    # File che, se cambiano, richiedono di reinstallare le dipendenze.
    manifests: tuple[str, ...] = ()
    path_prefix: str = ""  # aggiunto al PATH (es. binari dei pacchetti)


NODE_IMAGE = "node:22-slim"
# PHP: l'immagine di WordPress ha php-cli (8.x) ed è spesso già presente sulla macchina.
PHP_IMAGE_DEFAULT = "wordpress:latest"
PYTHON_IMAGE = "ghcr.io/astral-sh/uv:python3.12-bookworm-slim"


def detect_stack(root: str | Path) -> Stack | None:
    root = Path(root)
    if (root / "package.json").exists():
        lock = next(
            (
                f
                for f in ("pnpm-lock.yaml", "yarn.lock", "package-lock.json")
                if (root / f).exists()
            ),
            None,
        )
        install = {
            "pnpm-lock.yaml": ["npx", "--yes", "pnpm", "install", "--frozen-lockfile"],
            "yarn.lock": ["npx", "--yes", "yarn", "install", "--frozen-lockfile"],
            "package-lock.json": ["npm", "ci", "--no-audit", "--no-fund"],
        }.get(lock or "", ["npm", "install", "--no-audit", "--no-fund"])
        return Stack(
            "node",
            NODE_IMAGE,
            install,
            ("node_modules",),
            ("package.json", *((lock,) if lock else ())),
            "/work/node_modules/.bin",
        )
    if (root / "pyproject.toml").exists() or (root / "requirements.txt").exists():
        if (root / "uv.lock").exists():
            install = ["uv", "sync", "--frozen"]
        elif (root / "pyproject.toml").exists():
            install = [
                "sh",
                "-c",
                "uv venv .venv && uv pip install --python .venv -e '.[dev,test]' "
                "|| uv pip install --python .venv -e . pytest",
            ]
        else:
            install = [
                "sh",
                "-c",
                "uv venv .venv && uv pip install --python .venv -r requirements.txt pytest",
            ]
        manifests = tuple(
            f for f in ("pyproject.toml", "uv.lock", "requirements.txt") if (root / f).exists()
        )
        return Stack("python", PYTHON_IMAGE, install, (".venv",), manifests, "/work/.venv/bin")
    if (root / "composer.json").exists() or any(root.glob("*.php")) or any(root.glob("*/*.php")):
        # Niente installazione (composer non c'è nell'immagine): basta per `php -l` e per i
        # test che non hanno dipendenze.
        return Stack("php", get_settings().sandbox_php_image or PHP_IMAGE_DEFAULT)
    return None


def docker_available() -> bool:
    if not shutil.which("docker"):
        return False
    try:
        return (
            subprocess.run(
                ["docker", "info", "--format", "{{.ServerVersion}}"],
                capture_output=True,
                timeout=10,
            ).returncode
            == 0
        )
    except (OSError, subprocess.SubprocessError):
        return False


def sandbox_dir(workspace_id: str) -> Path:
    return Path(get_settings().data_dir).expanduser() / "sandboxes" / workspace_id


def manifest_hash(root: Path, stack: Stack) -> str:
    digest = hashlib.sha256(stack.image.encode())
    for name in stack.manifests:
        path = root / name
        if path.exists():
            digest.update(name.encode() + path.read_bytes())
    return digest.hexdigest()


def sync_copy(source: Path, dest: Path, overlay: dict[str, str] | None, stack: Stack | None) -> int:
    """Copia aggiornata del workspace in `dest` (+ le modifiche proposte). File copiati."""
    skip = set(stack.deps) if stack else set()
    wanted: dict[str, Path] = {}
    for rel in files.list_files(source):
        if rel.split("/", 1)[0] in skip:
            continue
        wanted[rel] = source / rel
    dest.mkdir(parents=True, exist_ok=True)
    # Via i file che non ci sono più (tranne le cartelle delle dipendenze, montate a parte).
    for path in sorted(dest.rglob("*"), reverse=True):
        # Un collegamento lasciato da un comando porterebbe fuori la prossima copia, che gira qui
        # e non nel container: si toglie sempre (la copia non ne contiene).
        if path.is_symlink():
            path.unlink()
            continue
        rel = path.relative_to(dest).as_posix()
        if rel.split("/", 1)[0] in skip:
            continue
        if path.is_file() and rel not in wanted and rel not in (overlay or {}):
            path.unlink()
        elif path.is_dir() and not any(path.iterdir()):
            path.rmdir()
    copied = 0
    for rel, src in wanted.items():
        target = dest / rel
        try:
            stat = src.stat()
        except OSError:
            continue
        if target.exists():
            t = target.stat()
            if (t.st_size, int(t.st_mtime)) == (stat.st_size, int(stat.st_mtime)):
                continue
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, target)
        copied += 1
    for rel, content in (overlay or {}).items():
        target = dest / rel
        if not target.resolve().is_relative_to(dest.resolve()):
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        # Data vecchia: alla prossima copia il file originale torna a sovrascriverla.
        os.utime(target, (0, 0))
        copied += 1
    return copied


def user_args() -> list[str]:
    """I file scritti nel container restano dell'utente. Su Windows ci pensa Docker Desktop."""
    return [] if os.name == "nt" else ["--user", f"{os.getuid()}:{os.getgid()}"]


_SHELL_PYTHON = re.compile(r"\bpython3?\s+(?:-(?![mc]\b)\w+\s+)*[^\s;|&<>-][^\s;|&<>]*\.py\b")


def runs_python_file(argv: list[str]) -> bool:
    """`python cartella/prova.py`: Python cerca i moduli in `cartella`, non nella root, e il codice
    del progetto non si trova (misurato: un lavoro speso a rincorrere quell'errore). Con `-m` e
    `-c` la root c'è già."""
    if argv[:1] == ["bash"]:
        return bool(_SHELL_PYTHON.search(argv[-1]))
    for i, word in enumerate(argv):
        if Path(word).name in ("python", "python3"):
            options = itertools.takewhile(lambda a: not a.endswith(".py"), argv[i + 1 :])
            return any(a.endswith(".py") for a in argv[i + 1 :]) and all(
                a.startswith("-") and a not in ("-m", "-c") for a in options
            )
    return False


def docker_args(
    work: Path, deps_root: Path, stack: Stack | None, argv: list[str], *, network: bool
) -> list[str]:
    image = stack.image if stack else PYTHON_IMAGE
    args = [
        "docker",
        "run",
        "--rm",
        "--init",
        "--network",
        "bridge" if network else "none",
        *user_args(),
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges",
        # Si scrive solo nella copia del workspace, nelle dipendenze e in /tmp (in memoria;
        # eseguibile, perché alcuni strumenti lanciano binari da lì).
        "--read-only",
        "--tmpfs",
        "/tmp:rw,exec,size=1g",
        *LIMITS,
        "-e",
        "HOME=/tmp",
        "-e",
        "CI=1",
        "-e",
        "NO_COLOR=1",
        "-e",
        "npm_config_cache=/tmp/.npm",
        "-e",
        "UV_CACHE_DIR=/tmp/.uv",
        "-e",
        "UV_PROJECT_ENVIRONMENT=/work/.venv",
        "-v",
        f"{work}:/work",
        "-w",
        "/work",
    ]
    if runs_python_file(argv):
        args += ["-e", "PYTHONPATH=/work"]
    if stack:
        for dep in stack.deps:
            (deps_root / dep).mkdir(parents=True, exist_ok=True)
            args += ["-v", f"{deps_root / dep}:/work/{dep}"]
        if stack.path_prefix:
            base = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
            args += ["-e", f"PATH={stack.path_prefix}:{base}"]
    return [*args, image, *argv]


async def _remove_container(name: str) -> None:
    proc = await asyncio.create_subprocess_exec(
        "docker", "rm", "-f", name,
        stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
    )  # fmt: skip
    await proc.wait()


async def _run(args: list[str], limit_s: int) -> tuple[int | None, str, int]:
    start = time.perf_counter()
    cleanup = None
    if args[:2] == ["docker", "run"] and "-d" not in args:
        # Chiudere il client non ferma il container: serve un nome per rimuoverlo. E l'output
        # arriva già qui: nel registro di Docker occuperebbe solo disco.
        name = f"aiorch-run-{secrets.token_hex(6)}"
        args = [*args[:2], "--name", name, "--log-driver", "none", *args[2:]]
        cleanup = partial(_remove_container, name)
    code, text = await run_limited(args, limit_s, OUTPUT_CHARS, cleanup=cleanup)
    return code, text, int((time.perf_counter() - start) * 1000)


@dataclass
class SandboxResult:
    exit_code: int | None
    output: str
    duration_ms: int
    installed: bool = False  # dipendenze installate in questo giro
    install_output: str = ""


_locks: dict[str, asyncio.Lock] = {}


async def run(
    workspace_id: str,
    root: str | Path,
    argv: list[str],
    overlay: dict[str, str] | None = None,
    limit_s: int = RUN_TIMEOUT_S,
) -> SandboxResult:
    """Esegue `argv` nella sandbox del workspace (copia + modifiche proposte, senza rete)."""
    root = Path(root)
    base = sandbox_dir(workspace_id)
    work, deps_root = base / "work", base / "deps"
    stack = await asyncio.to_thread(detect_stack, root)
    async with _locks.setdefault(workspace_id, asyncio.Lock()):
        await asyncio.to_thread(sync_copy, root, work, overlay, stack)
        result = SandboxResult(None, "", 0)
        if stack and stack.install:
            marker = deps_root / ".manifest"
            wanted = await asyncio.to_thread(manifest_hash, root, stack)
            if not marker.exists() or marker.read_text() != wanted:
                code, out, _ = await _run(
                    docker_args(work, deps_root, stack, stack.install, network=True),
                    INSTALL_TIMEOUT_S,
                )
                result.installed, result.install_output = True, out
                if code != 0:
                    result.exit_code, result.output = (
                        code,
                        (
                            "Installazione delle dipendenze non riuscita "
                            f"({' '.join(stack.install)}):\n{out}"
                        ),
                    )
                    return result
                marker.parent.mkdir(parents=True, exist_ok=True)
                marker.write_text(wanted)
        code, out, duration = await _run(
            docker_args(work, deps_root, stack, argv, network=False), limit_s
        )
    result.exit_code, result.output, result.duration_ms = code, out, duration
    return result


def clear(workspace_id: str) -> None:
    """Toglie copia e dipendenze della sandbox (si rifanno al prossimo comando)."""
    shutil.rmtree(sandbox_dir(workspace_id), ignore_errors=True)
