"""Verifiche automatiche sulle modifiche proposte, prima della revisione.

Una revisione a sola lettura non prova niente («approvato senza prove»), e i modelli finiscono
per inventare verifiche mai fatte («validati con php -l»). Qui il tavolo esegue davvero i
controlli che non chiedono niente a nessuno, nella sandbox (copia del workspace + modifiche in
sospeso, senza internet): la sintassi dei file PHP (`php -l`), i test PHP del progetto che
girano da soli, `npm test` dei progetti Node e, per i plugin WordPress, la prova in un
WordPress usa e getta (attivazione, shortcode, pagine: `wordpress.py`). L'esito è un comando
eseguito come gli altri: il revisore lo vede e la verifica lo conta come prova.
"""

import asyncio
import json
import re
import uuid
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import CommandRun, EditProposal, Workspace, utcnow
from app.sandbox import test_output
from app.workspace import files

AUTO_REASON = "verifica automatica della sintassi delle modifiche proposte"
SMOKE_REASON = "prova automatica del plugin in un WordPress usa e getta, prima e dopo le modifiche"
TESTS_REASON = "test del progetto eseguiti in automatico sulle modifiche proposte"
LINT_TIMEOUT_S = 120
TEST_TIMEOUT_S = 120
MAX_TEST_FILES = 5
TEST_FILE = re.compile(r"(?:^|/)tests?/(?:[^/]+/)*(?:test[-_][^/]*|[^/]*(?:[-_]test|Test))\.php$")
# Chi ha bisogno di PHPUnit nella sandbox non c'è: lanciato da solo fallirebbe sempre.
NEEDS_RUNNER = re.compile(r"PHPUnit|extends\s+\\?\w*TestCase")
# Un comando sh: `php -l` su ogni file, esito non zero se almeno uno ha errori.
LINT_SCRIPT = 'for f in "$@"; do php -l "$f" || status=1; done; exit ${status:-0}'


@dataclass(frozen=True)
class AutoCheck:
    command: str
    exit_code: int | None
    output: str
    ok: bool


async def pending_files(
    session: AsyncSession, conversations: list[uuid.UUID], suffix: str = ""
) -> list[str]:
    """File con modifiche proposte (in sospeso) in queste conversazioni, senza doppioni."""
    if not conversations:
        return []
    query = select(EditProposal.path).where(
        EditProposal.conversation_id.in_(conversations), EditProposal.status == "pending"
    )
    if suffix:
        query = query.where(EditProposal.path.like(f"%{suffix}"))
    return sorted(set(await session.scalars(query)))


async def php_files(session: AsyncSession, conversations: list[uuid.UUID]) -> list[str]:
    return await pending_files(session, conversations, ".php")


async def lint_php(
    session: AsyncSession,
    workspace: Workspace,
    conversations: list[uuid.UUID],
    overlay: dict[str, str] | None,
    record_in: uuid.UUID | None,
) -> AutoCheck | None:
    """`php -l` sui file PHP proposti, nella sandbox; registrato in `record_in` (la conversazione
    dell'autore, così chi rivede e la verifica lo trovano). None: niente da controllare o
    sandbox non disponibile."""
    from app.sandbox import runner

    paths = await php_files(session, conversations)
    if not paths or not await asyncio.to_thread(runner.docker_available):
        return None
    result = await runner.run(
        str(workspace.id), workspace.root_path, ["sh", "-c", LINT_SCRIPT, "php-lint", *paths],
        overlay=overlay, limit_s=LINT_TIMEOUT_S,
    )  # fmt: skip
    command = "php -l " + " ".join(paths)
    ok = result.exit_code == 0
    session.add(CommandRun(
        workspace_id=workspace.id, conversation_id=record_in, command=command,
        reason=AUTO_REASON, status="done" if ok else "failed", exit_code=result.exit_code,
        output=result.output, duration_ms=result.duration_ms, decided_at=utcnow(),
    ))  # fmt: skip
    await session.commit()
    return AutoCheck(command, result.exit_code, result.output, ok)


def standalone_tests(root: str, overlay: dict[str, str] | None) -> list[str]:
    """I file di test PHP del progetto (anche quelli nuovi, solo proposti) eseguibili con `php`."""
    found: list[str] = []
    for rel in sorted(set(files.list_files(root)) | set(overlay or {})):
        if not TEST_FILE.search(rel):
            continue
        content = (overlay or {}).get(rel)
        if content is None:
            content = (Path(root) / rel).read_text(encoding="utf-8", errors="replace")
        if not NEEDS_RUNNER.search(content):
            found.append(rel)
    return found[:MAX_TEST_FILES]


NPM_DEFAULT_TEST = "no test specified"


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return ""


def has_npm_test(package_json: str) -> bool:
    """Il progetto ha uno script «test» vero (non quello finto messo da `npm init`)."""
    try:
        script = (json.loads(package_json).get("scripts") or {}).get("test")
    except (ValueError, AttributeError):
        return False
    return isinstance(script, str) and bool(script.strip()) and NPM_DEFAULT_TEST not in script


async def project_tests(
    session: AsyncSession,
    workspace: Workspace,
    conversations: list[uuid.UUID],
    overlay: dict[str, str] | None,
    record_in: uuid.UUID | None,
) -> list[AutoCheck]:
    """Esegue i test del progetto con le modifiche proposte. Un test che falliva già senza le
    modifiche non si conta: non è colpa di questo lavoro."""
    from app.sandbox import runner

    if not overlay or not await pending_files(session, conversations):
        return []
    stack = await asyncio.to_thread(runner.detect_stack, workspace.root_path)
    if stack is None:
        return []
    if stack.name == "php":
        paths = await asyncio.to_thread(standalone_tests, workspace.root_path, overlay)
        commands = [["php", path] for path in paths]
    elif stack.name == "node":
        # Lo script «test» del progetto (anche proposto), come lo lancerebbe l'utente.
        package = overlay.get("package.json")
        commands = (
            [["npm", "test", "--silent"]]
            if has_npm_test(
                package
                if package is not None
                else await asyncio.to_thread(_read, Path(workspace.root_path) / "package.json")
            )
            else []
        )
    else:
        commands = []
    if not commands or not await asyncio.to_thread(runner.docker_available):
        return []
    done: list[AutoCheck] = []
    for argv in commands:
        result = await runner.run(
            str(workspace.id), workspace.root_path, argv, overlay=overlay, limit_s=TEST_TIMEOUT_S,
        )  # fmt: skip
        ok = result.exit_code == 0
        existed = argv[0] != "php" or (Path(workspace.root_path) / argv[1]).is_file()
        if not ok and existed:
            before = await runner.run(
                str(workspace.id), workspace.root_path, argv, limit_s=TEST_TIMEOUT_S
            )
            if before.exit_code != 0:
                continue
        command = " ".join(a for a in argv if a != "--silent")
        session.add(CommandRun(
            workspace_id=workspace.id, conversation_id=record_in, command=command,
            reason=TESTS_REASON, status="done" if ok else "failed", exit_code=result.exit_code,
            output=result.output, duration_ms=result.duration_ms, decided_at=utcnow(),
        ))  # fmt: skip
        done.append(AutoCheck(command, result.exit_code, result.output, ok))
    await session.commit()
    return done


NEW_TESTS_NOTE = (
    "Falliscono solo test nuovi, scritti in questo lavoro ({files}): può sbagliare il test e non "
    "il codice."
)


async def broken_tests(
    session: AsyncSession, conversations: list[uuid.UUID], root: str | None = None
) -> str:
    """I test automatici che falliscono (conta l'ultima esecuzione di ognuno), con ciò che ogni
    test si aspettava; vuoto se passano tutti. Con `root` dice se sono tutti test nuovi."""
    if not conversations:
        return ""
    rows = await session.scalars(
        select(CommandRun)
        .where(CommandRun.conversation_id.in_(conversations), CommandRun.reason == TESTS_REASON)
        .order_by(CommandRun.created_at)
    )
    failed = [c for c in {c.command: c for c in rows}.values() if c.exit_code != 0]
    parts = [
        f"$ {c.command} → uscita {c.exit_code}\n{test_output.failures(c.output)}" for c in failed
    ]
    named = sorted({path for c in failed for path in test_output.failing_files(c.output)})
    if root and named:
        existing = await asyncio.to_thread(
            lambda: [path for path in named if (Path(root) / path).is_file()]
        )
        if not existing:
            parts.append(NEW_TESTS_NOTE.format(files=", ".join(named[:5])))
    return "\n".join(parts)


async def wordpress_smoke(
    session: AsyncSession,
    workspace: Workspace,
    conversations: list[uuid.UUID],
    overlay: dict[str, str] | None,
    record_in: uuid.UUID | None,
) -> AutoCheck | None:
    """Prova funzionale del plugin WordPress, com'è e con le modifiche proposte; registrata come
    comando eseguito. None: nessuna modifica, non è un plugin, Docker o immagini assenti."""
    from app.sandbox import wordpress

    if not overlay or not await pending_files(session, conversations):
        return None
    done = await wordpress.smoke_test(str(workspace.id), workspace.root_path, overlay)
    if done is None:
        return None
    result, command, duration = done
    session.add(CommandRun(
        workspace_id=workspace.id, conversation_id=record_in, command=command,
        reason=SMOKE_REASON, status="done" if result.ok else "failed",
        exit_code=0 if result.ok else 1, output=result.text, duration_ms=duration,
        decided_at=utcnow(),
    ))  # fmt: skip
    await session.commit()
    return AutoCheck(command, 0 if result.ok else 1, result.text, result.ok)
