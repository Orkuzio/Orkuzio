"""Server MCP: workspace e memoria a disposizione di Claude Code e di ogni client MCP.

Endpoint: http://127.0.0.1:8010/mcp/ (streamable HTTP). Spento finché non lo si abilita in
Impostazioni → VS Code; poi serve l'header «Authorization: Bearer <token>».

Privacy: i client MCP (Claude Code, Cursor…) mandano ciò che leggono ai loro modelli cloud,
quindi i workspace «solo locale» non sono esposti, né i ricordi che vengono da lì.
In sola lettura tranne `remember` (aggiunge un ricordo), `delegate_to_team` (avvia un lavoro al
tavolo) e `apply_proposal`/`reject_proposal`, che decidono le modifiche proposte con le stesse
regole del pannello Modifiche: un file si scrive solo con `apply_proposal`, chiamato dal client.
"""

import asyncio
import uuid
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload
from starlette.types import ASGIApp, Receive, Scope, Send

from app.config import get_settings
from app.db.models import CommandRun, EditProposal, Team, TeamRun, Workspace
from app.db.session import get_sessionmaker
from app.indexer.service import get_indexer
from app.memory.extraction import FACT_KINDS
from app.memory.service import get_memory
from app.orchestration.editor import Diagnostic, Selection, editor_request
from app.security import audit, integrations, policy
from app.services.proposals import (
    ProposalConflict,
    apply_with_chain,
    reject_proposal,
    run_proposals,
)
from app.services.team.manager import get_manager
from app.workspace import files
from app.workspace.sandbox import WorkspacePathError

mcp = MCPServer(
    "ORKUZIO",
    instructions=(
        "Workspace e memoria personale dell'utente. Usa search_code per trovare il codice di un "
        "concetto, read_file per leggerlo, recall per ciò che si è già deciso o risolto, "
        "remember per salvare decisioni e soluzioni durevoli. Per affidare un lavoro al tavolo "
        "degli agenti: delegate_to_team (con file, selezione e diagnostiche dell'editor), poi "
        "run_status per seguirlo, list_proposals per le modifiche proposte e apply_proposal o "
        "reject_proposal per deciderle, solo su richiesta dell'utente."
    ),
)


async def _shared_workspaces() -> list[Workspace]:
    async with get_sessionmaker()() as session:
        rows = await session.scalars(
            select(Workspace)
            .where(Workspace.privacy_policy != "local_only")
            .order_by(Workspace.name)
        )
        return list(rows)


async def _workspace(name: str) -> Workspace:
    """Per nome, id o cartella (quella aperta nell'editor)."""
    wanted = name.strip()
    for workspace in await _shared_workspaces():
        if wanted.lower() in (workspace.name.lower(), str(workspace.id)) or (
            wanted.rstrip("/") == workspace.root_path.rstrip("/")
        ):
            return workspace
    raise ToolError(
        f"Workspace «{name}» non trovato (o è solo locale e non si condivide via MCP). "
        "Usa list_workspaces."
    )


@mcp.tool()
async def list_workspaces() -> list[dict[str, Any]]:
    """Workspace condivisi (i «solo locale» restano privati): nome e cartella."""
    return [{"name": w.name, "root_path": w.root_path} for w in await _shared_workspaces()]


@mcp.tool()
async def search_code(workspace: str, query: str, limit: int = 8) -> list[dict[str, Any]]:
    """Cerca nel codice di un workspace per significato e per parole (indice ibrido).
    Restituisce i pezzi più pertinenti con file, righe e simbolo."""
    ws = await _workspace(workspace)
    indexer = get_indexer()
    if indexer is None:
        raise ToolError("Indice non disponibile")
    hits = await indexer.search(ws.id, query, max(1, min(limit, 20)))
    return [{"path": h.path, "lines": f"{h.start_line}-{h.end_line}", "symbol": h.symbol,
             "text": h.text} for h in hits]  # fmt: skip


@mcp.tool()
async def read_file(
    workspace: str, path: str, start_line: int = 1, end_line: int | None = None
) -> str:
    """Legge un file di testo di un workspace (con numeri di riga)."""
    ws = await _workspace(workspace)
    try:
        content = await asyncio.to_thread(files.read_text, ws.root_path, path, start_line, end_line)
    except (WorkspacePathError, ValueError, OSError) as exc:
        raise ToolError(str(exc)) from exc
    numbered = "\n".join(
        f"{n:>5}  {line}" for n, line in enumerate(content.text.splitlines(), content.start_line)
    )
    return f"{content.path} (righe {content.start_line}-{content.end_line} di " \
           f"{content.total_lines})\n{numbered}"  # fmt: skip


@mcp.tool()
async def recall(query: str, workspace: str | None = None, limit: int = 8) -> list[dict[str, Any]]:
    """Ricordi pertinenti dalla memoria a lungo termine: profilo, preferenze, decisioni,
    problemi e soluzioni. Con `workspace` anche quelli di quel progetto."""
    memory = get_memory()
    if memory is None:
        raise ToolError("Memoria non disponibile")
    ws = await _workspace(workspace) if workspace else None
    found = await memory.recall(query, ws.id if ws else None, max(1, min(limit, 20)),
                                min_score=0.3)  # fmt: skip
    return [{"kind": r.fact.kind, "subject": r.fact.subject, "content": r.fact.content,
             "score": r.score} for r in found]  # fmt: skip


@mcp.tool()
async def remember(
    content: str, kind: str = "fact", subject: str = "", workspace: str | None = None
) -> str:
    """Salva un ricordo durevole (una frase con progetto, modulo e file). `kind`: profile,
    preference, decision, problem, solution, project o fact."""
    memory = get_memory()
    if memory is None:
        raise ToolError("Memoria non disponibile")
    if len(content.strip()) < 8:
        raise ToolError("Ricordo troppo corto")
    ws = await _workspace(workspace) if workspace else None
    fact = await memory.add_fact(
        content, kind=kind if kind in FACT_KINDS else "fact", subject=subject,
        workspace_id=ws.id if ws else None, source="agent", confidence=0.8,
    )  # fmt: skip
    return "Lo sapevo già." if fact is None else f"Ricordato ({fact.id})."


# --- tavolo: delega, stato, modifiche proposte ------------------------------------------------

DIFF_CHARS = 20_000
TEXT_CHARS = 4000


def _uuid(value: str, what: str) -> uuid.UUID:
    try:
        return uuid.UUID(value.strip())
    except ValueError as exc:
        raise ToolError(f"{what} non valido: {value}") from exc


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit] + "…"


def _links(team_id: uuid.UUID, run_id: uuid.UUID) -> dict[str, str]:
    base = get_settings().ui_url.rstrip("/")
    return {"table": f"{base}/team?team={team_id}&run={run_id}",
            "trace": f"{base}/trace?r={run_id.hex[:16]}"}  # fmt: skip


async def _shared(session: AsyncSession, workspace_id: uuid.UUID | None) -> Workspace:
    """Il workspace di un tavolo, se si condivide via MCP (stessa regola di list_workspaces)."""
    workspace = await session.get(Workspace, workspace_id) if workspace_id else None
    if workspace is None or workspace.privacy_policy == "local_only":
        raise ToolError(
            "Questo tavolo non è di un workspace condiviso (i «solo locale» restano privati)"
        )
    return workspace


async def _team(
    session: AsyncSession, workspace: str | None, team_id: str | None
) -> tuple[Team, Workspace, bool]:
    """Il tavolo scelto, o il primo del workspace, o uno nuovo con gli agenti predefiniti (come la
    delega dalla chat). Privacy: solo tavoli di un workspace condiviso."""
    from app.services.team.setup import load_team, team_for_workspace

    ws = await _workspace(workspace) if workspace else None
    created = False
    if team_id:
        team = await load_team(session, _uuid(team_id, "team_id"))
        if team is None:
            raise ToolError("Tavolo non trovato")
        owner = await _shared(session, team.workspace_id)
        if ws is not None and owner.id != ws.id:
            raise ToolError("Il tavolo è di un altro workspace: scegline uno dello stesso")
        ws = owner
    elif ws is None:
        raise ToolError("Serve il workspace (nome, id o cartella) o il tavolo (team_id)")
    else:
        found = await session.scalar(
            select(Team.id).where(Team.workspace_id == ws.id).order_by(Team.created_at).limit(1)
        )
        team = await load_team(session, found) if found else None
        if team is None:
            team = await team_for_workspace(session, f"Tavolo · {ws.name}", ws.id)
            session.add(team)
            await session.commit()
            created = True
    if not any(a.seated is not False for a in team.agents):
        raise ToolError("Il tavolo non ha agenti")
    return team, ws, created


@mcp.tool()
async def delegate_to_team(
    request: str,
    workspace: str | None = None,
    team_id: str | None = None,
    file: str | None = None,
    selection: Selection | None = None,
    diagnostics: list[Diagnostic] | None = None,
) -> dict[str, Any]:
    """Affida un lavoro al tavolo degli agenti e restituisce subito `run_id` e i link al tavolo e
    alla traccia. `workspace`: nome, id o cartella aperta nell'editor (oppure `team_id`). Con
    `file`, `selection` (righe) e `diagnostics` (errori del linter o del compilatore) il tavolo
    parte dal punto esatto. Le modifiche restano proposte: si vedono con list_proposals."""
    if policy.stop_active():
        raise ToolError("Arresto di emergenza attivo: riprendi prima dall'app")
    manager = get_manager()
    if manager is None:
        raise ToolError("Il tavolo non è pronto: riprova tra poco")
    async with get_sessionmaker()() as session:
        team, ws, created = await _team(session, workspace, team_id)
        try:
            text = editor_request(request, ws.root_path, file=file, selection=selection,
                                  diagnostics=diagnostics)  # fmt: skip
        except WorkspacePathError as exc:
            raise ToolError(str(exc)) from exc
        if len(text) < 3:
            raise ToolError("Niente da affidare al tavolo: scrivi la richiesta")
        run_id = await manager.start(team.id, text, state={"source": "mcp"})
        if run_id is None:
            raise ToolError("Tavolo non trovato")
        await audit.record(
            None, session=session, kind="admin", name="delegate", outcome="ok", actor="mcp",
            request_id=run_id.hex[:16],
            args={"team": team.name, "created_team": created, "file": file or ""},
        )  # fmt: skip
        await session.commit()
        return {"run_id": str(run_id), "team_id": str(team.id), "team_name": team.name,
                "workspace": ws.name, "created_team": created,
                "links": _links(team.id, run_id)}  # fmt: skip


async def _run(session: AsyncSession, run_id: str) -> tuple[TeamRun, Team]:
    run = await session.scalar(
        select(TeamRun).where(TeamRun.id == _uuid(run_id, "run_id"))
        .options(selectinload(TeamRun.tasks))
    )  # fmt: skip
    team = await session.get(Team, run.team_id) if run else None
    if run is None or team is None:
        raise ToolError("Lavoro non trovato")
    await _shared(session, team.workspace_id)
    return run, team


def _proposal(p: EditProposal, *, diff: bool) -> dict[str, Any]:
    out: dict[str, Any] = {"id": str(p.id), "path": p.path, "kind": p.kind,
                           "status": p.status, "explanation": p.explanation}  # fmt: skip
    if diff:
        out["diff"] = _clip(p.diff, DIFF_CHARS)
        out["diff_truncated"] = len(p.diff) > DIFF_CHARS
    return out


@mcp.tool()
async def run_status(run_id: str) -> dict[str, Any]:
    """Stato di un lavoro al tavolo: fase, compiti, esito della verifica (verified, approved,
    contradicted, rejected, unreviewed), sintesi, modifiche proposte e cosa aspetta l'utente."""
    async with get_sessionmaker()() as session:
        run, team = await _run(session, run_id)
        state = run.state or {}
        conversations = [t.conversation_id for t in run.tasks if t.conversation_id]
        proposals = await run_proposals(session, state, conversations)
        waiting_commands = list(await session.scalars(
            select(CommandRun.command).where(CommandRun.conversation_id.in_(conversations),
                                             CommandRun.status == "pending")
        )) if conversations else []  # fmt: skip
    manager = get_manager()
    live = manager.live.get(run.id) if manager else None
    running = live is not None and not live.finished
    needs_you = []
    if running and live is not None and live.consent_request is not None:
        needs_you.append("Il tavolo chiede il permesso di usare modelli cloud: rispondi dal tavolo")
    if waiting_commands:
        needs_you.append(f"{len(waiting_commands)} comandi da approvare dal tavolo")
    pending = [p for p in proposals if p.status == "pending"]
    if pending and not running:
        needs_you.append(f"{len(pending)} modifiche da approvare (list_proposals)")
    counts: dict[str, int] = {}
    for p in proposals:
        counts[p.status] = counts.get(p.status, 0) + 1
    verification = state.get("verification")
    return {
        "run_id": str(run.id), "team": team.name, "status": run.status,
        "phase": live.phase if running and live is not None else None,
        "request": _clip(run.request, TEXT_CHARS), "plan": run.plan_notes,
        "tasks": [{"agent": t.agent_name, "section": t.section_name, "status": t.status,
                   "instruction": _clip(t.instruction, 300)} for t in run.tasks],
        "verification": ({"status": verification.get("status"),
                          "label": verification.get("label"),
                          "evidence": verification.get("evidence") or []}
                         if verification else None),
        "summary": _clip(run.summary, TEXT_CHARS), "error": run.error,
        "proposals": counts, "waiting_commands": waiting_commands, "needs_you": needs_you,
        "links": _links(team.id, run.id),
    }  # fmt: skip


@mcp.tool()
async def list_proposals(
    run_id: str, status: str | None = "pending", with_diff: bool = True
) -> list[dict[str, Any]]:
    """Modifiche proposte da un lavoro al tavolo, con spiegazione e diff. `status`: pending
    (predefinito), applied, rejected, reverted, oppure vuoto per tutte."""
    async with get_sessionmaker()() as session:
        run, _ = await _run(session, run_id)
        conversations = [t.conversation_id for t in run.tasks if t.conversation_id]
        proposals = await run_proposals(session, run.state, conversations)
    return [_proposal(p, diff=with_diff) for p in proposals if not status or p.status == status]


async def _decidable(session: AsyncSession, proposal_id: str) -> tuple[EditProposal, Workspace]:
    proposal = await session.get(EditProposal, _uuid(proposal_id, "proposal_id"))
    if proposal is None:
        raise ToolError("Proposta non trovata")
    return proposal, await _shared(session, proposal.workspace_id)


@mcp.tool()
async def apply_proposal(proposal_id: str) -> dict[str, Any]:
    """Applica una modifica proposta (scrive il file), come dal pannello Modifiche: se parte da
    altre ancora in attesa sullo stesso file applica prima quelle; se il file è cambiato nel
    frattempo rifiuta. Da usare solo quando l'utente lo chiede."""
    async with get_sessionmaker()() as session:
        proposal, workspace = await _decidable(session, proposal_id)
        try:
            before = await apply_with_chain(session, proposal, workspace)
        except ProposalConflict as exc:
            raise ToolError(str(exc)) from exc
        except (WorkspacePathError, OSError) as exc:
            raise ToolError(str(exc)) from exc
        await audit.record(
            None, session=session, kind="proposal", name="applica modifica", actor="mcp",
            outcome="done", args={"paths": [proposal.path]},
            detail=f"{1 + len(before)} modifiche applicate in {workspace.name}",
        )  # fmt: skip
        await session.commit()
        return {**_proposal(proposal, diff=False),
                "also_applied": [str(p.id) for p in before]}  # fmt: skip


@mcp.tool(name="reject_proposal")
async def reject_proposal_tool(proposal_id: str) -> dict[str, Any]:
    """Rifiuta una modifica proposta (il file non cambia)."""
    async with get_sessionmaker()() as session:
        proposal, _ = await _decidable(session, proposal_id)
        try:
            reject_proposal(proposal)
        except ProposalConflict as exc:
            raise ToolError(str(exc)) from exc
        await session.commit()
        return _proposal(proposal, diff=False)


class AccessGuard:
    """Server spento finché non lo si abilita nelle impostazioni; poi serve un token."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            async with get_sessionmaker()() as session:
                access = await integrations.load(session)
            headers = dict(scope.get("headers") or [])
            if not access.enabled:
                message = "Integrazione spenta: si abilita in Impostazioni → VS Code"
                await _refuse(send, 403, message)
                return
            if not integrations.accepts(access, headers.get(b"authorization", b"").decode()):
                await _refuse(send, 401, "Token mancante o non valido")
                return
        await self.app(scope, receive, send)


async def _refuse(send: Send, status: int, message: str) -> None:
    await send({"type": "http.response.start", "status": status,
                "headers": [(b"content-type", b"text/plain; charset=utf-8")]})  # fmt: skip
    await send({"type": "http.response.body", "body": message.encode()})


def mcp_app() -> ASGIApp:
    return AccessGuard(mcp.streamable_http_app(streamable_http_path="/", stateless_http=True))


__all__ = ["mcp", "mcp_app"]
