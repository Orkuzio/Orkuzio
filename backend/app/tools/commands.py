"""Comandi nel workspace (piano, fase 5): lista ammessa + conferma dell'utente.

Un agente chiede `run_command`; il comando parte solo se:
1. comincia come una delle voci della lista ammessa (es. `npm test`, `uv run pytest`,
   `git diff`); `*` vale per una parola qualsiasi;
2. l'utente lo approva dall'interfaccia (o ha scelto di approvare da sé quelli ammessi).

Niente shell: gli argomenti passano così come sono (`;`, `|`, `>` restano testo). Fa eccezione la
sandbox, se l'utente lo abilita (`sandbox_shell`): lì una shell vede solo la copia. Il processo
gira nella cartella del workspace con un ambiente ridotto, un tempo massimo e l'output tagliato.
"""

import asyncio
import os
import re
import shlex
import time
import uuid
from dataclasses import dataclass, field

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import AppSetting, CommandRun, utcnow
from app.tools.process import run_limited

SETTINGS_KEY = "command_settings"
DEFAULT_ALLOWLIST = [
    "npm test",
    "npm run test",
    "npm run lint",
    "npm run typecheck",
    "npm run build",
    "npx tsc --noEmit",
    "npx jest",
    "npx vitest run",
    "npx eslint",
    "bun test",
    "bun run test",
    "pnpm test",
    "yarn test",
    "pytest",
    "python -m pytest",
    "uv run pytest",
    "uv run ruff check",
    "uv run pyright",
    "go test",
    "go vet",
    "cargo test",
    "cargo check",
    "cargo build",
    "make test",
    "php -l",
    "vendor/bin/phpunit",
    "git status",
    "git diff",
    "git log",
    "git show",
    # Solo per guardare: leggono e contano, non cambiano niente.
    "cat",
    "head",
    "tail",
    "ls",
    "wc",
    "grep",
]
APPROVAL_TIMEOUT_S = 600
RUN_TIMEOUT_S = 180
OUTPUT_CHARS = 12_000
KEPT_ENV = (
    "PATH",
    "HOME",
    "LANG",
    "LC_ALL",
    "TERM",
    "USER",
    "SHELL",
    "TMPDIR",
    "NVM_DIR",
    "PNPM_HOME",
    "VIRTUAL_ENV",
    "UV_CACHE_DIR",
    # Windows: senza queste molti programmi non partono.
    "SYSTEMROOT",
    "SYSTEMDRIVE",
    "COMSPEC",
    "PATHEXT",
    "USERPROFILE",
    "APPDATA",
    "LOCALAPPDATA",
    "PROGRAMFILES",
    "TEMP",
    "TMP",
)


@dataclass(frozen=True)
class CommandSettings:
    allowlist: list[str] = field(default_factory=lambda: list(DEFAULT_ALLOWLIST))
    # Approva da sé i comandi della lista (senza chiedere ogni volta).
    auto_approve: bool = False
    # Esegue i comandi in una sandbox Docker (copia del workspace, senza rete).
    sandbox: bool = True
    # Nella sandbox anche i comandi fuori dalla lista partono senza chiedere: lavorano su una
    # copia isolata, senza rete e con limiti, quindi non toccano i file veri. Visto dal vivo:
    # un compito fermo un'ora per un «php -r» di verifica, e il ping pong delle conferme.
    sandbox_all: bool = True
    # Nella sandbox anche una shell (pipe, `&&`, redirezioni). Fuori non c'è mai.
    sandbox_shell: bool = False


async def load_command_settings(session: AsyncSession) -> CommandSettings:
    setting = await session.get(AppSetting, SETTINGS_KEY)
    value = setting.value if setting and isinstance(setting.value, dict) else {}
    allowlist = value.get("allowlist")
    return CommandSettings(
        allowlist=[str(a) for a in allowlist]
        if isinstance(allowlist, list)
        else list(DEFAULT_ALLOWLIST),
        auto_approve=bool(value.get("auto_approve")),
        sandbox=bool(value.get("sandbox", True)),
        sandbox_all=bool(value.get("sandbox_all", True)),
        sandbox_shell=bool(value.get("sandbox_shell")),
    )


async def save_command_settings(session: AsyncSession, settings: CommandSettings) -> None:
    value = {
        "allowlist": settings.allowlist,
        "auto_approve": settings.auto_approve,
        "sandbox": settings.sandbox,
        "sandbox_all": settings.sandbox_all,
        "sandbox_shell": settings.sandbox_shell,
    }
    setting = await session.get(AppSetting, SETTINGS_KEY)
    if setting is None:
        session.add(AppSetting(key=SETTINGS_KEY, value=value))
    else:
        setting.value = value
    await session.commit()


def parse_command(command: str) -> list[str]:
    try:
        argv = shlex.split(command)
    except ValueError as exc:
        raise ValueError(f"Comando non valido: {exc}") from exc
    if not argv:
        raise ValueError("Comando vuoto")
    return argv


NO_SHELL = (
    "Qui non c'è una shell: `>`, `<<`, `|`, `;` e `&&` non funzionano, e un comando alla volta. "
    "Per creare o cambiare un file usa create_file o propose_edit, poi lancia il comando (per "
    "esempio `npm test`)."
)


def uses_shell(command: str) -> bool:
    """Il comando conta su una shell (redirezioni, pipe, più comandi)? Fuori dalle virgolette:
    il codice passato a `node -e` o `python -c` non conta."""
    lexer = shlex.shlex(command, posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    try:
        tokens = list(lexer)
    except ValueError:  # virgolette aperte: di solito il resto di un heredoc
        return "<<" in command
    return any(t and set(t) <= set(";<>|&()") and set(t) & set(";<>|&") for t in tokens)


# Ciò che solo una shell capisce, oltre agli operatori: variabili, sostituzioni, jolly, più righe,
# `NOME=valore comando`, comandi interni.
_SHELL_ONLY = re.compile(
    r"[\n$`*?~]|^\s*(?:\w+=|(?:cd|export|source|set|for|while|if|test|\[|!)\s)"
)
# Operatori che, con `pipefail`, non nascondono un errore: l'uscita 0 vale per tutto il comando.
_HONEST = re.compile(r"&&|\||[<>]+&?|&>>?|>\|")


SANDBOX_ROOT = "/work"


def from_root(command: str, root: str, in_sandbox: bool) -> str:
    """Il comando con i percorsi giusti per dove gira. Il modello conosce la cartella vera del
    progetto, che nella sandbox è `/work`; e un `cd` iniziale verso la root è di troppo, perché
    si parte già da lì."""
    if in_sandbox:
        command = re.sub(rf"(?<![\w.-]){re.escape(root)}(?![\w.-])", SANDBOX_ROOT, command)
        root = SANDBOX_ROOT
    return re.sub(rf"^\s*cd\s+(['\"]?){re.escape(root)}/?\1\s*&&\s*", "", command)


def needs_shell(command: str) -> bool:
    return uses_shell(command) or bool(_SHELL_ONLY.search(command))


def shell_argv(command: str) -> list[str]:
    return ["bash", "-o", "pipefail", "-c", command]


def exit_code_counts(command: str) -> bool:
    """L'uscita 0 prova che è andato tutto bene? No se un pezzo può fallire senza che si veda:
    `pytest; echo ok`, `pytest || true`, più righe, `echo $(pytest)`."""
    if not needs_shell(command):
        return True
    if re.search(r"\n|`|\$\(|^\s*!", command.strip()):
        return False
    lexer = shlex.shlex(command, posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    try:
        tokens = list(lexer)
    except ValueError:
        return False
    operators = [t for t in tokens if t and set(t) <= set(";<>|&()")]
    return all(_HONEST.fullmatch(t) for t in operators)


def allowed(argv: list[str], allowlist: list[str]) -> str | None:
    """La voce della lista che ammette il comando, o None."""
    for entry in allowlist:
        pattern = entry.split()
        if (
            pattern
            and len(argv) >= len(pattern)
            and all(p == "*" or p == a for p, a in zip(pattern, argv, strict=False))
        ):
            return entry
    return None


class CommandBroker:
    """Comandi in attesa di una decisione dell'utente (id → risposta)."""

    def __init__(self) -> None:
        self._pending: dict[uuid.UUID, asyncio.Future[bool]] = {}

    def wait_for(self, command_id: uuid.UUID) -> asyncio.Future[bool]:
        future: asyncio.Future[bool] = asyncio.get_running_loop().create_future()
        self._pending[command_id] = future
        return future

    def decide(self, command_id: uuid.UUID, approve: bool) -> bool:
        future = self._pending.pop(command_id, None)
        if future is None or future.done():
            return False
        future.set_result(approve)
        return True

    def forget(self, command_id: uuid.UUID) -> None:
        self._pending.pop(command_id, None)


broker = CommandBroker()

_docker: tuple[float, bool] | None = None


def sandbox_ready() -> bool:
    """Docker risponde? (rilette ogni minuto: si può avviare dopo il backend)."""
    global _docker  # noqa: PLW0603
    from app.sandbox import runner

    if _docker is None or time.monotonic() - _docker[0] > 60:
        _docker = (time.monotonic(), runner.docker_available())
    return _docker[1]


def _env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k in KEPT_ENV}
    env["CI"] = "1"  # i test non aspettano input e non aprono watcher
    env["NO_COLOR"] = "1"
    return env


async def execute(
    argv: list[str], cwd: str, timeout_s: int = RUN_TIMEOUT_S
) -> tuple[int | None, str, int]:
    """(exit code, output unito e tagliato, durata in ms). Exit code None = tempo scaduto."""
    start = time.perf_counter()
    try:
        code, text = await run_limited(argv, timeout_s, OUTPUT_CHARS, cwd=cwd, env=_env())
    except FileNotFoundError:
        return 127, f"Comando non trovato: {argv[0]}", 0
    except ValueError as exc:
        return 126, str(exc), 0
    return code, text, int((time.perf_counter() - start) * 1000)


async def mark(session: AsyncSession, run: CommandRun, **changes: object) -> None:
    for key, value in changes.items():
        setattr(run, key, value)
    if "status" in changes and changes["status"] in ("approved", "rejected", "timeout"):
        run.decided_at = utcnow()
    await session.commit()
