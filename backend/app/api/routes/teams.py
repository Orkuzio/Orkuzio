import asyncio
import uuid
from collections.abc import AsyncIterator
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.sse import EventSourceResponse, ServerSentEvent
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import selectinload

from app.api.deps import ProviderDep, SessionDep, SessionmakerDep, SettingsDep
from app.api.schemas import (
    AgentGenerateIn,
    AgentSuggestionOut,
    AttachmentOut,
    DelegateIn,
    MessageOut,
    ProposalOut,
    SpecialistSuggestIn,
    TeamAgentIn,
    TeamAgentOut,
    TeamAgentPatch,
    TeamBudgetIn,
    TeamConsentIn,
    TeamDocumentIn,
    TeamIn,
    TeamOut,
    TeamPatch,
    TeamRunIn,
    TeamRunLive,
    TeamRunOut,
    TeamRunSummary,
    TeamSectionIn,
    TeamSectionOut,
    TeamSectionPatch,
)
from app.db.models import (
    Attachment,
    CommandRun,
    Message,
    Team,
    TeamAgent,
    TeamRun,
    TeamSection,
    Workspace,
)
from app.llm.base import ProviderError
from app.sandbox import user_tests
from app.services.attachments import file_path
from app.services.proposals import run_proposals
from app.services.team import give_budget, give_consent, load_team, team_for_workspace
from app.services.team.manager import TeamRunManager, set_manager
from app.services.team.setup import apply_table_changes, table_changes

router = APIRouter(prefix="/teams", tags=["teams"])


async def _team(session: SessionDep, team_id: uuid.UUID) -> Team:
    team = await load_team(session, team_id)
    if team is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Team non trovato")
    return team


async def _reload(session: SessionDep, team_id: uuid.UUID) -> Team:
    session.expire_all()
    return await _team(session, team_id)


@router.get("", response_model=list[TeamOut])
async def list_teams(session: SessionDep) -> list[Team]:
    rows = await session.scalars(
        select(Team)
        .options(
            selectinload(Team.sections), selectinload(Team.agents), selectinload(Team.documents)
        )
        .order_by(Team.created_at)
    )
    return list(rows)


@router.post("", response_model=TeamOut, status_code=status.HTTP_201_CREATED)
async def create_team(session: SessionDep, body: TeamIn) -> Team:
    if body.workspace_id and await session.get(Workspace, body.workspace_id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Workspace non trovato")
    team = await team_for_workspace(
        session, body.name.strip(), body.workspace_id
    ) if body.with_defaults else Team(
        name=body.name.strip(), workspace_id=body.workspace_id
    )  # fmt: skip
    session.add(team)
    await session.commit()
    return await _reload(session, team.id)


@router.get("/{team_id}", response_model=TeamOut)
async def get_team(session: SessionDep, team_id: uuid.UUID) -> Team:
    return await _team(session, team_id)


@router.patch("/{team_id}", response_model=TeamOut)
async def update_team(session: SessionDep, team_id: uuid.UUID, body: TeamPatch) -> Team:
    team = await _team(session, team_id)
    if body.name is not None:
        team.name = body.name.strip()
    if body.clear_workspace:
        team.workspace_id = None
    elif body.workspace_id is not None:
        if await session.get(Workspace, body.workspace_id) is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Workspace non trovato")
        changed = team.workspace_id != body.workspace_id
        team.workspace_id = body.workspace_id
        if changed:
            # Un altro progetto, un altro stack: il tavolo si adatta (nessuno viene eliminato).
            apply_table_changes(team, table_changes(team, await _stacks_of(session, team)))
    if body.coordinator_model is not None:
        team.coordinator_model = body.coordinator_model
    if body.review_model is not None:
        team.review_model = body.review_model
    await session.commit()
    return await _reload(session, team_id)


async def _stacks_of(session: SessionDep, team: Team) -> list[str]:
    from app.services.project import detected_stack

    workspace = await session.get(Workspace, team.workspace_id) if team.workspace_id else None
    return await detected_stack(workspace) if workspace else []


@router.get("/{team_id}/table-proposal")
async def table_proposal(session: SessionDep, team_id: uuid.UUID) -> list[dict[str, str]]:
    """Come adattare il tavolo al progetto (vuoto se è già adatto o senza workspace)."""
    team = await _team(session, team_id)
    if team.workspace_id is None:
        return []
    return table_changes(team, await _stacks_of(session, team))


@router.post("/{team_id}/table-proposal/apply", response_model=TeamOut)
async def apply_table_proposal(session: SessionDep, team_id: uuid.UUID) -> Team:
    team = await _team(session, team_id)
    if team.workspace_id is not None:
        apply_table_changes(team, table_changes(team, await _stacks_of(session, team)))
        await session.commit()
    return await _reload(session, team_id)


@router.delete("/{team_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_team(session: SessionDep, team_id: uuid.UUID) -> Response:
    team = await _team(session, team_id)
    for document in team.documents:  # le righe se ne vanno con il team, i file no
        file_path(document).unlink(missing_ok=True)
    await session.delete(team)
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# --- sezioni -----------------------------------------------------------------------------------


@router.post("/{team_id}/sections", response_model=TeamSectionOut, status_code=201)
async def add_section(session: SessionDep, team_id: uuid.UUID, body: TeamSectionIn) -> TeamSection:
    team = await _team(session, team_id)
    section = TeamSection(
        team_id=team.id, name=body.name.strip(), description=body.description.strip(),
        color=body.color, position=max((s.position for s in team.sections), default=-1) + 1,
    )  # fmt: skip
    session.add(section)
    await session.commit()
    return section


async def _section(session: SessionDep, team_id: uuid.UUID, section_id: uuid.UUID) -> TeamSection:
    section = await session.get(TeamSection, section_id)
    if section is None or section.team_id != team_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Sezione non trovata")
    return section


@router.patch("/{team_id}/sections/{section_id}", response_model=TeamSectionOut)
async def update_section(
    session: SessionDep, team_id: uuid.UUID, section_id: uuid.UUID, body: TeamSectionPatch
) -> TeamSection:
    section = await _section(session, team_id, section_id)
    for field in ("name", "description", "color", "position"):
        value = getattr(body, field)
        if value is not None:
            setattr(section, field, value.strip() if isinstance(value, str) else value)
    await session.commit()
    return section


@router.delete("/{team_id}/sections/{section_id}", status_code=204)
async def delete_section(
    session: SessionDep, team_id: uuid.UUID, section_id: uuid.UUID
) -> Response:
    """Elimina la sezione e i suoi agenti (esplicitamente: non dipende dal CASCADE del DB)."""
    section = await _section(session, team_id, section_id)
    agents = await session.scalars(select(TeamAgent).where(TeamAgent.section_id == section_id))
    for agent in agents:
        await session.delete(agent)
    await session.delete(section)
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# --- agenti --------------------------------------------------------------------------------------


def _check_specialist(slug: str) -> None:
    """L'agente usa uno specialista esistente e attivo (i profili storici lo sono)."""
    from app.agents.profiles import PROFILES
    from app.agents.specialists import get_specialist

    spec = get_specialist(slug)
    if spec is None and slug not in PROFILES:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, f"Specialista sconosciuto: {slug}"
        )
    if spec is not None and not spec.enabled:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, f"Specialista disattivato: {slug}"
        )


@router.post("/{team_id}/agents", response_model=TeamAgentOut, status_code=201)
async def add_agent(session: SessionDep, team_id: uuid.UUID, body: TeamAgentIn) -> TeamAgent:
    _check_specialist(body.profile)
    team = await _team(session, team_id)
    await _section(session, team_id, body.section_id)
    if any(a.name.lower() == body.name.strip().lower() for a in team.agents):
        raise HTTPException(status.HTTP_409_CONFLICT, "C'è già un agente con questo nome")
    agent = TeamAgent(
        team_id=team.id, section_id=body.section_id, name=body.name.strip(), model=body.model,
        persona=body.persona.strip(), can_edit=body.can_edit, profile=body.profile,
        auto_start=(body.auto_start or "").strip() or None,
        position=max((a.position for a in team.agents), default=-1) + 1,
    )  # fmt: skip
    session.add(agent)
    await session.commit()
    return agent


async def _agent(session: SessionDep, team_id: uuid.UUID, agent_id: uuid.UUID) -> TeamAgent:
    agent = await session.get(TeamAgent, agent_id)
    if agent is None or agent.team_id != team_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Agente non trovato")
    return agent


@router.patch("/{team_id}/agents/{agent_id}", response_model=TeamAgentOut)
async def update_agent(
    session: SessionDep, team_id: uuid.UUID, agent_id: uuid.UUID, body: TeamAgentPatch
) -> TeamAgent:
    agent = await _agent(session, team_id, agent_id)
    if body.section_id is not None:
        await _section(session, team_id, body.section_id)
        agent.section_id = body.section_id
    if body.profile is not None:
        _check_specialist(body.profile)
    for field in ("name", "model", "persona", "can_edit", "profile"):
        value = getattr(body, field)
        if value is not None:
            setattr(agent, field, value.strip() if isinstance(value, str) else value)
    if body.auto_start is not None:
        agent.auto_start = body.auto_start.strip() or None
    if body.seated is not None:
        agent.seated = body.seated
        agent.on_call = False  # scelta dell'utente: il coordinatore non lo richiama
    await session.commit()
    return agent


@router.get("/{team_id}/agent-suggestions", response_model=list[AgentSuggestionOut])
async def agent_suggestions(session: SessionDep, team_id: uuid.UUID) -> list[dict[str, object]]:
    """Agenti di sistema (Ada, Leo, Max…) che il tavolo non ha: si aggiungono con un clic."""
    from app.services.team.agents_catalog import missing_system_agents

    return missing_system_agents(await _team(session, team_id))


@router.post("/{team_id}/specialist-suggestions")
async def specialist_suggestions(
    session: SessionDep, team_id: uuid.UUID, body: SpecialistSuggestIn
) -> list[dict[str, object]]:
    """Specialisti utili alla richiesta che il tavolo non ha al lavoro (stack del progetto,
    parole della richiesta): da aggiungere o rimettere con un clic."""
    from app.services.project import detected_stack
    from app.services.team.agents_catalog import suggest_specialists

    team = await _team(session, team_id)
    if len(body.request.strip()) < 10:
        return []
    workspace = await session.get(Workspace, team.workspace_id) if team.workspace_id else None
    stacks = await detected_stack(workspace) if workspace else []
    return suggest_specialists(team, body.request, stacks)


@router.post("/{team_id}/agents/generate", response_model=AgentSuggestionOut)
async def generate_agent(
    session: SessionDep, provider: ProviderDep, team_id: uuid.UUID, body: AgentGenerateIn
) -> dict[str, object]:
    """Nome, personalità, competenze e specialista di un agente nuovo da una descrizione,
    scritti da un modello locale: una proposta da rivedere, non si salva niente."""
    from app.services.team.agents_catalog import generate

    team = await _team(session, team_id)
    section = await _section(session, team_id, body.section_id) if body.section_id else None
    try:
        return await generate(session, provider, team, body.description, section)
    except ProviderError as exc:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(exc)) from exc


@router.delete("/{team_id}/agents/{agent_id}", status_code=204)
async def delete_agent(session: SessionDep, team_id: uuid.UUID, agent_id: uuid.UUID) -> Response:
    await session.delete(await _agent(session, team_id, agent_id))
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# --- documenti del tavolo ------------------------------------------------------------------------


@router.post("/{team_id}/documents", response_model=AttachmentOut, status_code=201)
async def add_document(session: SessionDep, team_id: uuid.UUID, body: TeamDocumentIn) -> Attachment:
    """Lega un allegato caricato con POST /attachments al tavolo: vale per tutte le richieste."""
    await _team(session, team_id)
    attachment = await _free_attachment(session, body.attachment_id)
    attachment.team_id = team_id
    await session.commit()
    return attachment


@router.delete("/{team_id}/documents/{attachment_id}", status_code=204)
async def remove_document(
    session: SessionDep, team_id: uuid.UUID, attachment_id: uuid.UUID
) -> Response:
    attachment = await session.get(Attachment, attachment_id)
    if attachment is None or attachment.team_id != team_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Documento non trovato")
    file_path(attachment).unlink(missing_ok=True)
    await session.delete(attachment)
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# --- richieste al tavolo -------------------------------------------------------------------------


@router.get("/{team_id}/runs", response_model=list[TeamRunSummary])
async def list_runs(session: SessionDep, team_id: uuid.UUID, limit: int = 50) -> list[TeamRun]:
    rows = await session.scalars(
        select(TeamRun).where(TeamRun.team_id == team_id)
        .order_by(TeamRun.created_at.desc()).limit(limit)
    )  # fmt: skip
    return list(rows)


@router.get("/{team_id}/runs/{run_id}", response_model=TeamRunOut)
async def get_run(
    session: SessionDep, request: Request, team_id: uuid.UUID, run_id: uuid.UUID
) -> TeamRunOut:
    run = await session.scalar(
        select(TeamRun).where(TeamRun.id == run_id, TeamRun.team_id == team_id)
        .options(selectinload(TeamRun.tasks))
    )  # fmt: skip
    if run is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Richiesta non trovata")
    out = TeamRunOut.model_validate(run)
    manager = getattr(request.app.state, "team_runs", None)
    live = manager.status(run.id) if manager is not None else None
    if live is not None:
        out.live = TeamRunLive(**live)
    if run.status == "planned":
        out.simulation = (run.state or {}).get("simulation")
    out.conflicts = (run.state or {}).get("conflicts")
    out.usage = (run.state or {}).get("usage")
    out.advice = (run.state or {}).get("advice")
    tasks_by_conversation = {t.conversation_id: t.id for t in run.tasks if t.conversation_id}
    if tasks_by_conversation:
        waiting = await session.scalars(
            select(CommandRun)
            .where(CommandRun.conversation_id.in_(list(tasks_by_conversation)),
                   CommandRun.status == "pending")
            .order_by(CommandRun.created_at)
        )  # fmt: skip
        out.pending_commands = [
            {"id": str(c.id), "command": c.command, "reason": c.reason,
             "task_id": str(tasks_by_conversation.get(c.conversation_id))}  # type: ignore[arg-type]
            for c in waiting
        ]  # fmt: skip
    if run.attachment_ids:
        rows = await session.scalars(
            select(Attachment).where(Attachment.id.in_([uuid.UUID(i) for i in run.attachment_ids]))
        )
        by_id = {str(a.id): a for a in rows}
        out.attachments = [AttachmentOut.model_validate(by_id[i]) for i in run.attachment_ids
                           if i in by_id]  # fmt: skip
    # Correzione: le modifiche del lavoro precedente si approvano insieme, e prima.
    conversation_ids = [t.conversation_id for t in run.tasks if t.conversation_id]
    proposals = await run_proposals(session, run.state, conversation_ids)
    if proposals:
        out.proposals = [ProposalOut.model_validate(p) for p in proposals]
    if conversation_ids:
        messages = await session.scalars(
            select(Message).where(Message.conversation_id.in_(conversation_ids))
            .order_by(Message.created_at)
        )  # fmt: skip
        by_task = {t.conversation_id: str(t.id) for t in run.tasks}
        for m in messages:
            if m.role != "user":
                out.steps.setdefault(by_task[m.conversation_id], []).append(
                    MessageOut.model_validate(m)
                )
    return out


async def _free_attachment(session: SessionDep, attachment_id: uuid.UUID) -> Attachment:
    """Un allegato appena caricato, non ancora usato in una chat o in un tavolo."""
    attachment = await session.get(Attachment, attachment_id)
    if (
        attachment is None
        or attachment.conversation_id
        or attachment.team_id
        or (
            attachment.workspace_id or attachment.specialist_id  # documenti di progetto/specialista
        )
    ):
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"Allegato {attachment_id} non trovato")
    return attachment


async def _runnable(session: SessionDep, team_id: uuid.UUID, body: TeamRunIn) -> list[str]:
    # Come dipendenza gira prima dello stream: gli errori restano vere risposte 404/422.
    from app.security import policy

    if policy.stop_active():
        raise HTTPException(status.HTTP_423_LOCKED, "Arresto di emergenza attivo: riprendi prima")
    team = await _team(session, team_id)
    if not any(a.seated is not False for a in team.agents):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Il tavolo non ha agenti")
    for attachment_id in body.attachment_ids:
        await _free_attachment(session, attachment_id)
    return [str(i) for i in body.attachment_ids]


def get_team_runs(
    request: Request,
    provider: ProviderDep,
    sessionmaker: SessionmakerDep,
    settings: SettingsDep,
) -> TeamRunManager:
    """Il gestore dei lavori del tavolo dell'app (creato all'avvio, o al primo uso nei test)."""
    manager = getattr(request.app.state, "team_runs", None)
    if manager is None:
        manager = TeamRunManager(
            provider, sessionmaker, num_ctx=settings.agent_num_ctx,
            max_steps=settings.team_agent_max_steps, max_tokens=settings.team_run_max_tokens,
            max_tasks=settings.team_run_max_tasks,
        )  # fmt: skip
        request.app.state.team_runs = manager
        set_manager(manager)
    return manager


TeamRunsDep = Annotated[TeamRunManager, Depends(get_team_runs)]


@router.post("/{team_id}/runs", response_class=EventSourceResponse)
async def start_run(
    team_id: uuid.UUID,
    body: TeamRunIn,
    attachment_ids: Annotated[list[str], Depends(_runnable)],
    manager: TeamRunsDep,
) -> AsyncIterator[ServerSentEvent]:
    """Avvia il lavoro in background e ne manda gli eventi. Chiudere la pagina non lo ferma:
    ci si ricollega con GET …/events, lo si ferma con POST …/stop."""
    run_id = await manager.start(
        team_id, body.request.strip(), attachment_ids, simulate=body.simulate
    )
    if run_id is None:
        yield ServerSentEvent(data={"message": "Team non trovato"}, event="error")
        return
    async for event in manager.subscribe(run_id):
        yield event


@router.post("/{team_id}/runs/{run_id}/resume", status_code=status.HTTP_202_ACCEPTED)
async def resume_run(
    team_id: uuid.UUID, run_id: uuid.UUID, session: SessionDep, manager: TeamRunsDep
) -> dict[str, str]:
    """Riprende un lavoro fermato o in errore: parte solo da questo clic dell'utente."""
    from app.security import audit, policy

    if policy.stop_active():
        raise HTTPException(status.HTTP_423_LOCKED, "Arresto di emergenza attivo: riprendi prima")
    run = await session.get(TeamRun, run_id)
    if run is None or run.team_id != team_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Lavoro non trovato")
    if not await manager.resume(run_id):
        raise HTTPException(
            status.HTTP_409_CONFLICT, "Niente da riprendere: il lavoro non ha compiti non riusciti"
        )
    await audit.record(
        None, session=session, kind="admin", name="resume_run", outcome="ok", actor="utente",
        request_id=run_id.hex[:16], args={"team_id": str(team_id)},
    )  # fmt: skip
    await session.commit()
    return {"run_id": str(run_id)}


@router.post("/delegate", status_code=status.HTTP_202_ACCEPTED)
async def delegate(
    body: DelegateIn, session: SessionDep, manager: TeamRunsDep
) -> dict[str, object]:
    """Affida al tavolo una richiesta della chat: il lavoro parte in background e la sintesi torna
    nella chat quando finisce."""
    from app.orchestration import delegate as delegation
    from app.security import audit, policy

    if policy.stop_active():
        raise HTTPException(status.HTTP_423_LOCKED, "Arresto di emergenza attivo: riprendi prima")
    prepared = await delegation.prepare(session, body.conversation_id, body.team_id, body.request)
    run_id = await manager.start(
        prepared.team_id, prepared.request, state={"chat": str(body.conversation_id)}
    )
    if run_id is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Tavolo non trovato")
    link = f"/team?team={prepared.team_id}&run={run_id}"
    session.add(Message(
        conversation_id=body.conversation_id, role="assistant", model="tavolo",
        request_id=run_id.hex[:16],
        content=f"Affidato al tavolo «{prepared.team_name}»: la sintesi arriverà qui a lavoro "
        f"finito. [Segui il lavoro]({link})",
    ))  # fmt: skip
    await audit.record(
        None, session=session, kind="admin", name="delegate", outcome="ok", actor="utente",
        conversation_id=body.conversation_id, request_id=run_id.hex[:16],
        args={"team": prepared.team_name, "created_team": prepared.created_team},
    )  # fmt: skip
    await session.commit()
    return {"run_id": str(run_id), "team_id": str(prepared.team_id),
            "team_name": prepared.team_name, "created_team": prepared.created_team}  # fmt: skip


@router.get("/{team_id}/runs/{run_id}/events", response_class=EventSourceResponse)
async def run_events(
    team_id: uuid.UUID, run_id: uuid.UUID, manager: TeamRunsDep, after: int = 0
) -> AsyncIterator[ServerSentEvent]:
    """Si ricollega a un lavoro in corso: gli eventi dopo `after` (campo `seq`), poi i nuovi."""
    async for event in manager.subscribe(run_id, after):
        yield event


async def _start_planned(team_id: uuid.UUID, run_id: uuid.UUID, manager: TeamRunsDep) -> uuid.UUID:
    # Come dipendenza gira prima dello stream: gli errori restano vere risposte 409/423.
    from app.security import policy

    if policy.stop_active():
        raise HTTPException(status.HTTP_423_LOCKED, "Arresto di emergenza attivo: riprendi prima")
    if not await manager.execute_planned(run_id):
        raise HTTPException(status.HTTP_409_CONFLICT, "Non è un piano simulato da eseguire")
    return run_id


@router.post("/{team_id}/runs/{run_id}/execute", response_class=EventSourceResponse)
async def execute_planned(
    started: Annotated[uuid.UUID, Depends(_start_planned)], manager: TeamRunsDep
) -> AsyncIterator[ServerSentEvent]:
    """Esegue un piano simulato: stessi compiti, nessuna nuova pianificazione."""
    async for event in manager.subscribe(started):
        yield event


class PlanReviseIn(BaseModel):
    feedback: str = Field(min_length=3, max_length=4000)


class PlanTaskPatch(BaseModel):
    instruction: str = Field(min_length=1, max_length=4000)


def _plan_error(exc: Exception) -> HTTPException:
    return HTTPException(status.HTTP_409_CONFLICT, str(exc))


async def _start_revision(
    team_id: uuid.UUID, run_id: uuid.UUID, body: PlanReviseIn, manager: TeamRunsDep
) -> uuid.UUID:
    from app.services.team.plan_review import PlanError

    try:
        await manager.revise_planned(team_id, run_id, body.feedback)
    except PlanError as exc:
        raise _plan_error(exc) from exc
    return run_id


@router.post("/{team_id}/runs/{run_id}/revise", response_class=EventSourceResponse)
async def revise_plan(
    started: Annotated[uuid.UUID, Depends(_start_revision)], manager: TeamRunsDep
) -> AsyncIterator[ServerSentEvent]:
    """Piano da approvare: il coordinatore lo rifà seguendo il commento dell'utente."""
    async for event in manager.subscribe(started):
        yield event


@router.patch("/{team_id}/runs/{run_id}/tasks/{task_id}")
async def edit_plan_task(
    session: SessionDep, team_id: uuid.UUID, run_id: uuid.UUID, task_id: uuid.UUID,
    body: PlanTaskPatch,
) -> dict[str, Any]:  # fmt: skip
    """Piano da approvare: corregge l'istruzione di un compito."""
    from app.services.team.plan_review import PlanError, edit_task

    try:
        run = await edit_task(session, team_id, run_id, task_id, body.instruction)
    except PlanError as exc:
        raise _plan_error(exc) from exc
    return {"simulation": (run.state or {}).get("simulation") or []}


@router.delete("/{team_id}/runs/{run_id}/tasks/{task_id}")
async def remove_plan_task(
    session: SessionDep, team_id: uuid.UUID, run_id: uuid.UUID, task_id: uuid.UUID
) -> dict[str, Any]:
    """Piano da approvare: toglie un compito (chi ne dipendeva eredita le sue dipendenze)."""
    from app.services.team.plan_review import PlanError, remove_task

    try:
        run = await remove_task(session, team_id, run_id, task_id)
    except PlanError as exc:
        raise _plan_error(exc) from exc
    return {"simulation": (run.state or {}).get("simulation") or []}


@router.post("/{team_id}/runs/{run_id}/discard", status_code=status.HTTP_204_NO_CONTENT)
async def discard_plan(session: SessionDep, team_id: uuid.UUID, run_id: uuid.UUID) -> Response:
    """Piano da approvare: scartato, nessun agente lavora."""
    from app.services.team.plan_review import PlanError, discard

    try:
        await discard(session, team_id, run_id)
    except PlanError as exc:
        raise _plan_error(exc) from exc
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/{team_id}/runs/{run_id}/stop", status_code=status.HTTP_204_NO_CONTENT)
async def stop_run(team_id: uuid.UUID, run_id: uuid.UUID, manager: TeamRunsDep) -> Response:
    if not await manager.stop(run_id):
        raise HTTPException(status.HTTP_409_CONFLICT, "Il lavoro non è in corso")
    return Response(status_code=status.HTTP_204_NO_CONTENT)


class TestsIn(BaseModel):
    action: Literal["run", "skip"]


class TestsOut(BaseModel):
    commands: list[str]
    reason: str | None = None  # perché non si possono lanciare
    result: dict[str, Any] | None = None  # ultimo esito, o la scelta di saltare


async def _finished_run(
    session: SessionDep, team_id: uuid.UUID, run_id: uuid.UUID
) -> tuple[TeamRun, Workspace | None, list[uuid.UUID]]:
    run = await session.scalar(
        select(TeamRun).where(TeamRun.id == run_id, TeamRun.team_id == team_id)
        .options(selectinload(TeamRun.tasks))
    )  # fmt: skip
    if run is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Richiesta non trovata")
    if run.status != "done":
        raise HTTPException(status.HTTP_409_CONFLICT, "Il lavoro non è concluso")
    team = await _team(session, team_id)
    workspace = await session.get(Workspace, team.workspace_id) if team.workspace_id else None
    seeds = await user_tests.seed_conversations(session, run.state)
    return run, workspace, [*seeds, *(t.conversation_id for t in run.tasks if t.conversation_id)]


async def _tests_out(
    session: SessionDep,
    run: TeamRun,
    workspace: Workspace | None,
    conversations: list[uuid.UUID],
) -> TestsOut:
    result = (run.state or {}).get("user_tests")
    if workspace is None:
        return TestsOut(commands=[], reason="Il lavoro non ha un workspace.", result=result)
    overlay = await user_tests.overlay_of(session, conversations)
    argvs = await asyncio.to_thread(user_tests.test_commands, workspace.root_path, overlay)
    reason = (
        await user_tests.unavailable()
        if argvs
        else "Nel progetto non ho trovato un comando di test."
    )
    return TestsOut(commands=[" ".join(a) for a in argvs], reason=reason, result=result)


@router.get("/{team_id}/runs/{run_id}/tests", response_model=TestsOut)
async def get_tests(session: SessionDep, team_id: uuid.UUID, run_id: uuid.UUID) -> TestsOut:
    return await _tests_out(session, *await _finished_run(session, team_id, run_id))


@router.post("/{team_id}/runs/{run_id}/tests", response_model=TestsOut)
async def run_or_skip_tests(
    session: SessionDep, team_id: uuid.UUID, run_id: uuid.UUID, body: TestsIn
) -> TestsOut:
    """A fine lavoro l'utente lancia i test (nella sandbox) o decide di saltarli."""
    run, workspace, conversations = await _finished_run(session, team_id, run_id)
    if body.action == "skip":
        result: dict[str, Any] = {"status": "skipped"}
    else:
        current = await _tests_out(session, run, workspace, conversations)
        if workspace is None or current.reason:
            raise HTTPException(status.HTTP_409_CONFLICT, current.reason or "Nessun workspace")
        result = await user_tests.run_tests(session, workspace, conversations)
    run.state = {**(run.state or {}), "user_tests": result}
    await session.commit()
    return await _tests_out(session, run, workspace, conversations)


@router.post("/{team_id}/runs/{run_id}/fix", status_code=status.HTTP_202_ACCEPTED)
async def fix_failed_tests(
    session: SessionDep, team_id: uuid.UUID, run_id: uuid.UUID, manager: TeamRunsDep
) -> dict[str, str]:
    """I test sono falliti: un nuovo lavoro dello stesso tavolo corregge, partendo dalle
    modifiche proposte."""
    from app.security import policy

    if policy.stop_active():
        raise HTTPException(status.HTTP_423_LOCKED, "Arresto di emergenza attivo: riprendi prima")
    run, _, _ = await _finished_run(session, team_id, run_id)
    result = (run.state or {}).get("user_tests") or {}
    if result.get("status") != "failed":
        raise HTTPException(status.HTTP_409_CONFLICT, "Non ci sono test falliti da correggere")
    new_id = await manager.start(
        team_id, user_tests.fix_request(run.request, result), state={"seed_run": str(run_id)}
    )
    if new_id is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Tavolo non trovato")
    return {"run_id": str(new_id)}


@router.post("/{team_id}/runs/{run_id}/consent", status_code=status.HTTP_204_NO_CONTENT)
async def consent_run(team_id: uuid.UUID, run_id: uuid.UUID, body: TeamConsentIn) -> Response:
    """Risposta alla domanda «questo piano usa il cloud per…, confermi?»."""
    if not give_consent(run_id, body.allow):
        raise HTTPException(status.HTTP_409_CONFLICT, "Nessuna domanda in attesa per questo lavoro")
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/{team_id}/runs/{run_id}/budget", status_code=status.HTTP_204_NO_CONTENT)
async def budget_run(team_id: uuid.UUID, run_id: uuid.UUID, body: TeamBudgetIn) -> Response:
    """Risposta a «budget esaurito: continuo?» (lavoro, compito o giro di un agente)."""
    if not give_budget(run_id, body.key, body.allow):
        raise HTTPException(status.HTTP_409_CONFLICT, "Nessuna richiesta di budget in attesa")
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/{team_id}/stats")
async def team_stats(session: SessionDep, team_id: uuid.UUID) -> dict[str, int]:
    runs = await session.scalar(select(func.count()).where(TeamRun.team_id == team_id))
    return {"runs": runs or 0}


@router.post("/{team_id}/runs/{run_id}/advice/{advice_id:path}/apply")
async def apply_advice(
    session: SessionDep, team_id: uuid.UUID, run_id: uuid.UUID, advice_id: str
) -> dict[str, Any]:
    """Applica un consiglio sui modelli del lavoro (partenza Auto di un agente, scala Auto,
    modello della revisione, budget cloud). Restituisce il consiglio aggiornato."""
    from app.services.team.advice import AdviceError, apply

    run = await session.scalar(
        select(TeamRun).where(TeamRun.id == run_id, TeamRun.team_id == team_id)
    )
    if run is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Richiesta non trovata")
    try:
        return await apply(session, run, advice_id)
    except AdviceError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
