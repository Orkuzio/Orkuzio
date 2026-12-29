"""Approvazione automatica delle modifiche, per i progetti in cui l'utente l'ha accesa.

Di norma una modifica aspetta l'utente. Qui parte da sola solo quando il lavoro in chat è finito e
tutti i test del progetto passano nella sandbox, con le modifiche applicate, e il giudice
sull'obiettivo non trova niente da ridire. In ogni caso dubbio le
modifiche restano da approvare, e si dice perché. O si applicano tutte o nessuna, e si possono
annullare insieme."""

import asyncio
import logging
import re
from collections.abc import AsyncIterator
from pathlib import PurePosixPath

from fastapi.sse import ServerSentEvent
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.schemas import ProposalOut
from app.db.models import EditProposal, Workspace
from app.security import audit, policy
from app.services import proposals
from app.services.chat.final_check import FinalCheck
from app.services.chat.judge import Verdict
from app.services.chat.prepare import PreparedChat
from app.workspace.sandbox import resolve_in_workspace

log = logging.getLogger(__name__)

TEST_FILE = re.compile(
    r"(?:^|/)(?:tests?|__tests__|spec)/|(?:^|/)test_[^/]*$|[._-](?:test|spec)\.\w+$", re.I
)
WAITING = "Modifiche da approvare a mano: {why}."


def _obstacle(rows: list[EditProposal], edited: set[str]) -> str:
    """Perché queste modifiche vanno guardate da una persona anche se i test passano."""
    if any(p.path not in edited for p in rows):
        return "ce ne sono altre in attesa da prima"
    for p in rows:
        if any(part.startswith(".") for part in PurePosixPath(p.path).parts):
            return f"{p.path} è un file di configurazione nascosto"
        # Test che passano perché sono stati cambiati non provano niente.
        touched = any(re.match(r"-(?!--)", line) for line in p.diff.splitlines())
        if p.kind == "edit" and touched and TEST_FILE.search(p.path):
            return f"è cambiato un test che c'era già ({p.path})"
    return ""


def _in_order(rows: list[EditProposal], root: str, tested: dict[str, str]) -> bool:
    """Ogni modifica parte da dove finisce la precedente, e il risultato è quello provato."""
    state: dict[str, str | None] = {}
    for p in rows:
        if p.path not in state:
            target = resolve_in_workspace(root, p.path, must_exist=False)
            state[p.path] = target.read_text("utf-8") if target.is_file() else None
        if not proposals.fits(p, state[p.path]):
            return False
        state[p.path] = p.new_content
    return all(tested.get(path) == text for path, text in state.items())


def _apply_all(rows: list[EditProposal], workspace: Workspace) -> None:
    done: list[EditProposal] = []
    try:
        for p in rows:
            proposals.apply_proposal(p, workspace)
            done.append(p)
    except Exception:
        undo(done, workspace)
        raise


def undo(rows: list[EditProposal], workspace: Workspace) -> None:
    """Rimette i file com'erano: le proposte tornano in attesa con il rollback di chi chiama."""
    for p in reversed(rows):
        target = resolve_in_workspace(workspace.root_path, p.path, must_exist=False)
        proposals.restore(target, p.previous_content)


async def apply_verified(
    sessionmaker: async_sessionmaker[AsyncSession],
    prepared: PreparedChat,
    final: FinalCheck,
    verdict: Verdict | None,
) -> tuple[list[ProposalOut], str]:
    """(modifiche applicate, perché no). Vuoti tutti e due se l'opzione è spenta o non c'è niente
    da applicare."""
    if prepared.actor != "chat" or prepared.workspace_id is None or not final.edited:
        return [], ""
    async with sessionmaker() as session:
        workspace = await session.get(Workspace, prepared.workspace_id)
        if workspace is None or not workspace.auto_apply:
            return [], ""
        rows = list(
            await session.scalars(
                select(EditProposal)
                .where(
                    EditProposal.workspace_id == workspace.id,
                    EditProposal.conversation_id == prepared.conversation_id,
                    EditProposal.status == "pending",
                )
                .order_by(EditProposal.created_at)
            )
        )
        if not rows:
            return [], ""
        if not final.proved:
            why = "i test del progetto non le hanno confermate"
        elif verdict is None or not verdict.ok:
            why = (
                "il controllo sull'obiettivo ha un dubbio"
                if verdict is not None and verdict.problems
                else "il controllo sull'obiettivo non è arrivato in fondo"
            )
        elif policy.stop_active():
            why = "l'arresto di emergenza è attivo"
        elif policy.tainted(prepared.conversation_id):
            why = "nella chat è entrato contenuto esterno"
        else:
            why = _obstacle(rows, final.edited)
        try:
            if not why and not await asyncio.to_thread(
                _in_order, rows, workspace.root_path, prepared.overlay or {}
            ):
                why = "i file sono cambiati nel frattempo"
            if why:
                return [], WAITING.format(why=why)
            await asyncio.to_thread(_apply_all, rows, workspace)
        except (proposals.ProposalError, OSError, ValueError) as exc:
            await session.rollback()
            log.warning("Approvazione automatica non riuscita: %s", exc)
            return [], WAITING.format(why="non sono riuscito ad applicarle tutte")
        try:
            await audit.record(
                None, session=session, kind="proposal", name="approvazione automatica",
                actor="auto", outcome="done", request_id=prepared.request_id,
                conversation_id=prepared.conversation_id,
                args={"paths": sorted({p.path for p in rows})},
                detail=f"{len(rows)} modifiche applicate in {workspace.name}: test e obiettivo ok",
            )  # fmt: skip
            await session.commit()
        except BaseException:
            await asyncio.to_thread(undo, rows, workspace)
            raise
        return [ProposalOut.model_validate(p) for p in rows], ""


async def deliver(
    sessionmaker: async_sessionmaker[AsyncSession],
    prepared: PreparedChat,
    final: FinalCheck,
    verdict: Verdict | None,
    meta: dict[str, list[str]],
) -> AsyncIterator[ServerSentEvent]:
    """Gli eventi per l'interfaccia; in `meta` quali modifiche annullare insieme."""
    applied, waiting = await apply_verified(sessionmaker, prepared, final, verdict)
    for item in applied:
        yield ServerSentEvent(event="proposal", data=item.model_dump(mode="json"))
    if applied:
        meta["auto_applied"] = [str(item.id) for item in applied]
    if waiting:
        yield ServerSentEvent(event="notice", data={"text": waiting})
