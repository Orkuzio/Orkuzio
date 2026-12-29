"""Test a fine lavoro, lanciati (o saltati) dall'utente: girano nella sandbox, su una copia del
progetto con le modifiche ancora da approvare. Il clic è la conferma; fuori dalla sandbox non
parte niente."""

import asyncio
import json
import uuid
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import CommandRun, EditProposal, TeamRun, TeamTask, Workspace, utcnow
from app.sandbox import runner
from app.sandbox.autocheck import TEST_TIMEOUT_S, standalone_tests
from app.tools import commands

REASON = "Test lanciati dall'utente a fine lavoro"
OUTPUT_CHARS = 4000
MAX_CHAIN = 5  # correzioni di correzioni: oltre non si risale
FIX_OUTPUT_CHARS = 2500


async def seed_conversations(
    session: AsyncSession, state: dict[str, Any] | None
) -> list[uuid.UUID]:
    """Conversazioni dei lavori da cui parte una correzione (dal più vecchio): le loro modifiche
    sono la base di questo lavoro."""
    found: list[uuid.UUID] = []
    for _ in range(MAX_CHAIN):
        parent = (state or {}).get("seed_run")
        if not parent:
            break
        ids = await session.scalars(
            select(TeamTask.conversation_id)
            .where(TeamTask.run_id == uuid.UUID(parent), TeamTask.conversation_id.is_not(None))
            .order_by(TeamTask.position)
        )
        found = [*(i for i in ids if i), *found]
        run = await session.get(TeamRun, uuid.UUID(parent))
        state = run.state if run else None
    return found


def fix_request(request: str, result: dict[str, Any]) -> str:
    """La richiesta del lavoro che corregge i test falliti."""
    original = request.split("\nRichiesta originale: ")[-1].split("\nLe modifiche proposte")[0]
    return (
        "Correggi il lavoro precedente: con le sue modifiche i test falliscono.\n"
        f"Richiesta originale: {original}\n"
        "Le modifiche proposte allora sono già nei file che leggi: non rifarle, correggi solo ciò "
        "che fa fallire i test.\n"
        f"Comando: {result.get('command')} (uscita {result.get('exit_code')})\n"
        f"Output:\n{str(result.get('output') or '')[-FIX_OUTPUT_CHARS:]}"
    )


async def overlay_of(session: AsyncSession, conversations: list[uuid.UUID]) -> dict[str, str]:
    """File con le modifiche proposte nel lavoro e non ancora decise (l'ultima vince). Quelle già
    applicate sono nei file, quelle rifiutate non contano."""
    if not conversations:
        return {}
    rows = await session.scalars(
        select(EditProposal)
        .where(EditProposal.conversation_id.in_(conversations), EditProposal.status == "pending")
        .order_by(EditProposal.created_at)
    )
    return {p.path: p.new_content for p in rows}


def test_commands(root: str, overlay: dict[str, str]) -> list[list[str]]:
    """I comandi di test del progetto; vuoto se non se ne riconoscono."""
    stack = runner.detect_stack(root)
    if stack is None:
        return []
    if stack.name == "node":
        text = overlay.get("package.json")
        try:
            package = json.loads(text or (Path(root) / "package.json").read_text("utf-8"))
        except (OSError, ValueError):
            return []
        return [["npm", "test"]] if (package.get("scripts") or {}).get("test") else []
    if stack.name == "python":
        return [["pytest"]]
    return [["php", path] for path in standalone_tests(root, overlay)]


async def unavailable() -> str | None:
    ready = await asyncio.to_thread(commands.sandbox_ready)
    return None if ready else "Docker non risponde: i test non si possono lanciare in sicurezza."


async def run_tests(
    session: AsyncSession, workspace: Workspace, conversations: list[uuid.UUID]
) -> dict[str, Any]:
    """Esegue i test e li registra tra i comandi; si ferma al primo che fallisce."""
    overlay = await overlay_of(session, conversations)
    argvs = await asyncio.to_thread(test_commands, workspace.root_path, overlay)
    done: list[str] = []
    output, code = "", 0
    for argv in argvs:
        result = await runner.run(
            str(workspace.id), workspace.root_path, argv, overlay=overlay,
            limit_s=TEST_TIMEOUT_S * 3,
        )  # fmt: skip
        command = " ".join(argv)
        session.add(CommandRun(
            workspace_id=workspace.id, conversation_id=None, command=command, reason=REASON,
            status="done" if result.exit_code == 0 else "failed", exit_code=result.exit_code,
            output=result.output, duration_ms=result.duration_ms, decided_at=utcnow(),
        ))  # fmt: skip
        done.append(command)
        output, code = result.output, result.exit_code
        if code != 0:
            break
    return {
        "status": "passed" if code == 0 else "failed",
        "command": " && ".join(done),
        "exit_code": code,
        "output": output[-OUTPUT_CHARS:],
        "changes": len(overlay),
        "at": utcnow().isoformat(),
    }
