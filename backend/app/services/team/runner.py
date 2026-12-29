"""Esecuzione di un lavoro al tavolo: compiti in parallelo, revisione, riassunto."""

import asyncio
import contextlib
import logging
import re
import time
import uuid
from collections import defaultdict
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from typing import Any

from fastapi import HTTPException
from fastapi.sse import ServerSentEvent
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agents.auto import AUTO, Rung, load_options
from app.agents.language import written_in
from app.agents.profiles import profile_of
from app.agents.routing import rung_key
from app.api.schemas import ProposalOut
from app.db.models import (
    CommandRun,
    Conversation,
    EditProposal,
    Message,
    Team,
    TeamAgent,
    TeamRun,
    TeamTask,
    Workspace,
    utcnow,
)
from app.llm.base import ChatMessage, ModelProvider, ProviderError, TextDelta
from app.orchestration.assign import best_specialist
from app.orchestration.checkpoint import previous_attempt
from app.orchestration.code_context import README_SCAN_CHARS, project_readme, readme_rules
from app.orchestration.graph import TaskGraph
from app.orchestration.handoff import parse_handoff
from app.orchestration.lanes import Lanes
from app.orchestration.review_model import (
    AGENT,
    AUTO_DIFFERENT,
    ReviewerChoice,
    choose_reviewer,
    same_model,
)
from app.orchestration.verify import LABELS_EN, Command, verify
from app.runtime import capabilities
from app.runtime.context import MemoryQuery, build_context
from app.runtime.limits import Exceeded, RunUsage, check_run, check_task
from app.runtime.models import choose_models
from app.runtime.run import AgentResult, Limits, run_agent
from app.sandbox import user_tests
from app.sandbox.autocheck import broken_tests, lint_php, project_tests, wordpress_smoke
from app.services import run_titles, writer_policy
from app.services.attachments import image_part
from app.services.chat import (
    PreparedChat,
    resolve_ladder,
)
from app.services.chat.context import recorded_decisions
from app.services.chat.prompts import to_chat_message
from app.services.jobs import get_jobs
from app.services.proposals import withdraw_requested
from app.services.team import hybrid
from app.services.team.consent import (
    CONSENT_TIMEOUT_S,
    _consents,
    agent_ladder,
    artifacts_of,
    ask_budget,
    cloud_agents,
    cloud_allowed_by_budget,
    commands_of,
)
from app.services.team.material import (
    PLANNING_EXCERPT_CHARS,
    TableMaterial,
    load_material,
    material_budget,
    team_memory,
)
from app.services.team.names import buried_functions, names_note
from app.services.team.planning import (
    PRECISE_NOTE,
    PlannedTask,
    context_for,
    coordinator_rung,
    coordinator_think,
    ensure_editor,
    ensure_reviewer,
    mentioned_files,
    parse_plan,
    planning_messages,
    review_last,
    second_coordinator,
    simplify_plan,
    split_by_file,
    table_note,
    write_plan,
)
from app.services.team.prompts import (
    _event,
    _task_info,
    agent_header,
    ignored_classes,
    missing_names,
    summary_prompt,
    summary_system,
    task_prompt,
)
from app.services.team.review import (
    MAX_REVIEW_ROUNDS,
    edits,
    is_review,
    parse_extra_tasks,
    replan_messages,
    review_round,
    review_verdict,
)
from app.services.team.setup import load_team
from app.tools.extra_tools import web_settings
from app.workspace import files


async def create_run(
    sessionmaker: async_sessionmaker[AsyncSession],
    team_id: uuid.UUID,
    request: str,
    attachment_ids: list[str] | None = None,
    state: dict[str, Any] | None = None,
) -> uuid.UUID | None:
    """Registra un lavoro (stato «running», nessun compito ancora): None se il team non c'è."""
    async with sessionmaker() as session:
        if await session.get(Team, team_id) is None:
            return None
        run = TeamRun(team_id=team_id, request=request, attachment_ids=attachment_ids or None,
                      state=dict(state or {}))  # fmt: skip
        session.add(run)
        await session.commit()
        return run.id


async def run_team(
    provider: ModelProvider,
    sessionmaker: async_sessionmaker[AsyncSession],
    team_id: uuid.UUID,
    request: str,
    *,
    attachment_ids: list[str] | None = None,
    num_ctx: int | None = None,
    max_steps: int = 12,
) -> AsyncIterator[ServerSentEvent]:
    """Crea ed esegue un lavoro (senza gestore: per i test e per chi lo usa in linea)."""
    run_id = await create_run(sessionmaker, team_id, request, attachment_ids)
    if run_id is None:
        yield _event("error", message="Team non trovato")
        return
    async for event in execute_run(
        provider, sessionmaker, run_id, num_ctx=num_ctx, max_steps=max_steps
    ):
        yield event


def _rebuild(team: Team, rows: list[TeamTask]) -> list[PlannedTask | None]:
    """Il piano salvato, compito per compito (None se l'agente è stato tolto dal tavolo)."""
    agents = {a.id: a for a in team.agents}
    sections = {s.id: s for s in team.sections}
    planned: list[PlannedTask | None] = []
    for row in rows:
        agent = agents.get(row.agent_id) if row.agent_id else None
        section = sections.get(agent.section_id) if agent else None
        planned.append(
            PlannedTask(
                agent,
                section,
                row.instruction,
                tuple(row.depends_on or ()),
                origin=row.origin or "",
                round=row.round or 0,
                criteria=row.criteria or "",
            )  # fmt: skip
            if agent and section
            else None
        )
    return planned


async def _prepare_resume(
    sessionmaker: async_sessionmaker[AsyncSession], run_id: uuid.UUID
) -> tuple[dict[str, str], int]:
    """Prima di riprendere: i compiti interrotti tornano «pending» e le loro proposte non
    approvate vengono scartate (il compito le rifarà); l'overlay si ricostruisce dalle proposte
    in sospeso dei compiti già finiti. Restituisce (overlay, proposte scartate)."""
    async with sessionmaker() as session:
        rows = list(await session.scalars(
            select(TeamTask).where(TeamTask.run_id == run_id).order_by(TeamTask.position)
        ))  # fmt: skip
        stale = [r for r in rows if r.status in ("pending", "running")]
        finished = [r for r in rows if r.status not in ("pending", "running")]
        discarded = 0
        stale_conversations = [r.conversation_id for r in stale if r.conversation_id]
        if stale_conversations:
            for proposal in await session.scalars(
                select(EditProposal).where(
                    EditProposal.conversation_id.in_(stale_conversations),
                    EditProposal.status == "pending",
                )
            ):
                proposal.status = "rejected"
                discarded += 1
        for row in stale:
            # Il tentativo interrotto resta nello storico, con la sua conversazione.
            row.attempts = [
                {**a, "status": "interrupted"} if a.get("status") == "running" else a
                for a in row.attempts or []
            ]
            row.status, row.output, row.conversation_id = "pending", "", None
        overlay: dict[str, str] = {}
        done_conversations = [r.conversation_id for r in finished if r.conversation_id]
        if done_conversations:
            for proposal in await session.scalars(
                select(EditProposal)
                .where(
                    EditProposal.conversation_id.in_(done_conversations),
                    EditProposal.status == "pending",
                )
                .order_by(EditProposal.created_at)
            ):
                overlay[proposal.path] = proposal.new_content
        await session.commit()
    return overlay, discarded


async def simulate_plan(
    session: AsyncSession,
    team: Team,
    workspace: Workspace | None,
    planned: list[PlannedTask],
    task_ids: list[uuid.UUID],
    models: list[Any],
    normalize: Callable[[str], str],
) -> list[dict[str, Any]]:
    """Cosa farebbe ogni compito: specialista, modelli, strumenti e permessi, senza eseguirlo."""
    from app.agents.specialists import select_skills

    web_enabled = (await web_settings(session)).get("provider", "none") != "none"
    try:
        summary = (
            await asyncio.to_thread(files.project_summary, workspace.root_path)
            if workspace
            else None
        )
    except OSError:
        summary = None
    out = []
    has_git = await _has_git(workspace)
    for tid, task in zip(task_ids, planned, strict=True):
        granted = capabilities.resolve(
            mode="agent", profile=task.agent.profile, can_edit=task.agent.can_edit,
            workspace=workspace is not None, web_enabled=web_enabled,
        )  # fmt: skip
        usable = capabilities.for_request(
            capabilities.tools_for(granted, git=has_git), task.instruction
        )
        names = sorted({t.name for t in usable})
        spec = best_specialist(
            task.agent.profile, workspace, list(summary.stack) if summary else [],
            task.instruction,
        ).specialist  # fmt: skip
        try:
            ladder = await agent_ladder(session, task.agent, models, workspace, normalize)
            rungs = [{"model": r.label, "remote": r.remote} for r in ladder]
            problem = ""
        except HTTPException as exc:
            rungs, problem = [], str(exc.detail)
        skills = [k.ref for k in select_skills(spec, task.instruction, set(names))] if spec else []
        out.append({
            "task_id": str(tid), "agent": task.agent.name,
            "specialist": spec.ref if spec else task.agent.profile,
            "skills": skills,
            "models": rungs, "problem": problem, "tools": names,
            "edits": "edit" in granted, "commands": "commands" in granted,
            "web": "web" in granted, "capabilities": granted.as_dict(),
            "depends_on": list(task.depends_on),
        })  # fmt: skip
    return out


async def execute_run(
    provider: ModelProvider,
    sessionmaker: async_sessionmaker[AsyncSession],
    run_id: uuid.UUID,
    *,
    resume: bool = False,
    num_ctx: int | None = None,
    max_steps: int = 12,
    shutting_down: Callable[[], bool] = lambda: False,
    max_tokens: int | None = None,
    max_tasks: int | None = None,
    simulate: bool = False,
) -> AsyncIterator[ServerSentEvent]:
    """Esegue un lavoro già registrato, o lo riprende dai compiti non finiti (`resume`).

    Se il processo si ferma (`shutting_down`), il lavoro resta «running» per essere ripreso
    all'avvio; uno Stop dell'utente invece lo chiude come «stopped»."""
    # Budget di tempo: conta questa esecuzione, non la creazione del lavoro (un lavoro ripreso
    # dopo ore, o un piano simulato eseguito più tardi, non risulta già scaduto).
    session_started = utcnow()
    normalize: Callable[[str], str] = getattr(provider, "normalize", lambda ref: ref)
    server_of: Callable[[str], str] = getattr(provider, "server_of", lambda ref: "local")
    from app.config import get_settings

    max_tokens = max_tokens or get_settings().team_run_max_tokens
    max_tasks = max_tasks or get_settings().team_run_max_tasks
    max_minutes = get_settings().team_run_max_minutes
    max_cost = get_settings().team_run_max_cost_usd
    overlay: dict[str, str] = {}
    discarded = 0
    if resume:
        overlay, discarded = await _prepare_resume(sessionmaker, run_id)
    async with sessionmaker() as session:
        stored = await session.get(TeamRun, run_id)
        team = await load_team(session, stored.team_id) if stored else None
        if stored is None or team is None:
            yield _event("error", message="Lavoro o team non trovato")
            return
        request, state = stored.request, dict(stored.state or {})
        team_id = team.id
        if state.get("seed_run"):
            # Correzione di un lavoro precedente: si parte dalle sue modifiche in sospeso.
            seeds = await user_tests.seed_conversations(session, state)
            overlay = {**await user_tests.overlay_of(session, seeds), **overlay}
        workspace = await session.get(Workspace, team.workspace_id) if team.workspace_id else None
        material = await load_material(session, team, list(stored.attachment_ids or []))
        memory = await team_memory(session, team.id)
        rows = list(await session.scalars(
            select(TeamTask).where(TeamTask.run_id == run_id).order_by(TeamTask.position)
        ))  # fmt: skip
        notes = stored.plan_notes
    yield _event("run", run_id=str(run_id), team_id=str(team_id))
    planned_only = False  # simulazione finita: i compiti restano in attesa di «Esegui»
    if resume:
        yield _event("resumed", run_id=str(run_id), attempt=state.get("resumes", 0),
                     discarded=discarded)  # fmt: skip

    async def save_state(**changes: Any) -> None:
        state.update(changes)
        async with sessionmaker() as session:
            row = await session.get(TeamRun, run_id)
            assert row is not None
            row.state = dict(state)
            await session.commit()

    waits_lock = asyncio.Lock()

    async def note_wait(kind: str, who: str, started: datetime) -> None:
        """Un'attesa (GPU occupata, risposta dell'utente) per la traccia del lavoro."""
        ms = int((utcnow() - started).total_seconds() * 1000)
        if ms < MIN_WAIT_MS:
            return
        async with waits_lock:
            wait = {"kind": kind, "who": who, "at": started.isoformat(), "ms": ms}
            await save_state(waits=[*state.get("waits", []), wait][-MAX_WAITS:])

    try:
        # 1. Piano del coordinatore (sa cosa ha fatto il team nelle ultime esecuzioni); se il
        # lavoro riprende, il piano è quello salvato.
        yield _event("phase", phase="planning")
        models = await provider.list_models()
        async with sessionmaker() as session:
            from app.services.model_library import results as bench_results

            scores = await bench_results(session)
            try:
                coordinators = await resolve_ladder(
                    session, normalize(team.coordinator_model), models, None, think=False,
                    normalize=normalize, needs_tools=False,
                )  # fmt: skip
                if normalize(team.coordinator_model) == AUTO:
                    coordinator = coordinator_rung(coordinators, scores)
                else:
                    coordinator = coordinators[0]
            except HTTPException as exc:
                raise ProviderError(f"Coordinatore: {exc.detail}") from exc
        task_ids: list[uuid.UUID] = []

        async def decisions() -> str:
            # Come il README: solo a un coordinatore locale, il consenso al cloud viene dopo.
            return "" if coordinator.remote else await recorded_decisions(workspace, request)

        async def store(tasks: list[PlannedTask]) -> list[uuid.UUID]:
            async with sessionmaker() as session:
                rows = [
                    TeamTask(run_id=run_id, agent_id=t.agent.id, agent_name=t.agent.name,
                             section_name=t.section.name, position=len(task_ids) + i,
                             instruction=t.instruction, depends_on=list(t.depends_on),
                             origin=t.origin, round=t.round, criteria=t.criteria)
                    for i, t in enumerate(tasks)
                ]  # fmt: skip
                session.add_all(rows)
                await session.commit()
                ids = [r.id for r in rows]
            task_ids.extend(ids)
            return ids

        results: dict[int, TeamTask] = {}
        if rows:
            rebuilt = _rebuild(team, rows)
            task_ids.extend(r.id for r in rows)
            planned: list[PlannedTask] = []
            for i, (row, task) in enumerate(zip(rows, rebuilt, strict=True)):
                if task is None:  # agente tolto dal tavolo: il compito non può ripartire
                    async with sessionmaker() as session:
                        gone = await session.get(TeamTask, row.id)
                        assert gone is not None
                        if gone.status in ("pending", "running"):
                            gone.status, gone.output = "error", "Agente tolto dal tavolo"
                        await session.commit()
                        results[i] = gone
                    first = team.agents[0]
                    sections = {s.id: s for s in team.sections}
                    task = PlannedTask(first, sections[first.section_id], row.instruction,
                                       tuple(row.depends_on or ()))  # fmt: skip
                elif row.status in ("done", "error"):
                    results[i] = row
                planned.append(task)
        else:
            from app.services.team.plan_review import revision_text

            revisions = list(state.get("plan_revisions") or [])
            # Il README solo a un coordinatore locale: il consenso al cloud si chiede dopo il piano.
            readme = ""
            if workspace is not None and not coordinator.remote:
                text = await asyncio.to_thread(
                    project_readme, workspace.root_path, README_SCAN_CHARS
                )
                readme = readme_rules(text, request)
            messages = planning_messages(
                team, request, workspace, material.text(excerpt=PLANNING_EXCERPT_CHARS), memory,
                revision_text(revisions) if revisions else "", readme, await decisions(),
            )  # fmt: skip
            planning_started = time.monotonic()
            first = coordinator
            plan_text, coordinator, retried = await write_plan(
                provider, messages, first, lambda: second_coordinator(coordinators, first, scores)
            )
            planning_s = round(time.monotonic() - planning_started, 1)
            notes, planned = parse_plan(plan_text, team, request, with_resting=True)
            # Richiesta precisa (nomina file del progetto): niente analisi, un compito per chi
            # modifica, su tutti i punti.
            # (Non dopo un commento dell'utente sul piano: vale quello che ha chiesto lui.)
            if not revisions and workspace is not None and (named := await asyncio.to_thread(
                mentioned_files, request, workspace.root_path
            )):  # fmt: skip
                simpler = simplify_plan(planned)
                if len(simpler) < len(planned):  # tolti o uniti dei compiti: si dice perché
                    notes = PRECISE_NOTE.format(files=", ".join(named[:5]))
                planned = split_by_file(simpler, named)
            planned = ensure_editor(planned, team, request, workspace is not None)
            planned = review_last(ensure_reviewer(planned, team, request, workspace is not None))
            planned = planned[:max_tasks]  # budget: non più compiti di quanti ammessi
            async with sessionmaker() as session:
                stored_run = await session.get(TeamRun, run_id)
                assert stored_run is not None
                from app.services.project import detected_stack

                stacks = await detected_stack(workspace) if workspace else []
                proposal = table_note(team, planned, request, stacks)
                notes = " ".join(part for part in (retried, notes, proposal) if part)
                stored_run.plan_notes = notes
                stored_run.state = _with_timings(stored_run.state, planning_s=planning_s)
                await session.commit()
            await store(planned)
        yield _event(
            "plan", notes=notes, coordinator=coordinator.model,
            tasks=[_task_info(tid, t) for tid, t in zip(task_ids, planned, strict=True)],
        )  # fmt: skip
        if simulate:
            # Simulazione: piano, agenti, modelli e strumenti previsti; nessuno lavora.
            async with sessionmaker() as session:
                preview = await simulate_plan(
                    session, team, workspace, planned, task_ids, models, normalize
                )
                asking = await cloud_agents(session, planned, models, workspace, normalize)
                stored_run = await session.get(TeamRun, run_id)
                assert stored_run is not None
                stored_run.status = "planned"
                stored_run.state = {**(stored_run.state or {}), "simulation": preview}
                await session.commit()
            yield _event("simulation", tasks=preview, cloud=[
                {"agent": a["agent"], "models": a["models"]} for a in asking
            ])  # fmt: skip
            planned_only = True
            yield _event("planned", run_id=str(run_id))
            return
        # Il lavoro parte: gli agenti a riposo scelti dal coordinatore tornano al tavolo.
        async with sessionmaker() as session:
            await _seat_chosen(session, planned)
            await session.commit()
        for i, row in sorted(results.items()):
            yield _event(
                "task_done", task_id=str(task_ids[i]), status=row.status, output=row.output,
                model=row.model, stats=row.stats, error=None,
            )  # fmt: skip

        # 2. Cloud: una sola domanda per tutto il piano (o il budget del giorno lo permette).
        # Se il lavoro riprende, la risposta data prima vale ancora.
        async with sessionmaker() as session:
            asking = await cloud_agents(session, planned, models, workspace, normalize)
            if (
                asking
                and state.get("consent") is None
                and await cloud_allowed_by_budget(session, models)
            ):
                await save_state(consent=True)
        cloud_only = frozenset(a["agent_id"] for a in asking if not a["local"])
        if not asking:
            consent = bool(state.get("consent"))  # nessun agente cloud: resta locale
        elif state.get("consent") is not None:
            consent = bool(state["consent"])
        elif state.get("unattended"):
            # Routine: nessuno può rispondere alla domanda sul cloud, si resta in locale.
            consent = False
            await save_state(consent=False)
        else:
            yield _event("phase", phase="consent")
            future: asyncio.Future[bool] = asyncio.get_running_loop().create_future()
            _consents[run_id] = future
            yield _event("consent_request", run_id=str(run_id), agents=[
                {"agent": a["agent"], "models": a["models"]} for a in asking
            ])  # fmt: skip
            asked = utcnow()
            try:
                consent = await asyncio.wait_for(future, CONSENT_TIMEOUT_S)
            except TimeoutError:
                consent = False
            finally:
                _consents.pop(run_id, None)
            await note_wait("consent", "tu", asked)
            await save_state(consent=consent)
            yield _event("consent", allow=consent)
        yield _event("phase", phase="working")
        # Con il cloud negato chi ha solo modelli cloud non può lavorare: niente compiti nuovi.
        unavailable = frozenset() if consent else cloud_only

        # 3. Compiti: ognuno parte appena sono finiti quelli da cui dipende. I modelli cloud
        # lavorano in parallelo; quelli locali in fila per server (non stanno insieme in VRAM,
        # ma due server diversi lavorano insieme). Le modifiche proposte sono visibili a chi
        # viene dopo; la revisione può chiedere un giro di correzioni; se qualcosa fallisce il
        # coordinatore può aggiungere compiti.
        summary = (
            await asyncio.to_thread(files.project_summary, workspace.root_path)
            if workspace
            else None
        )
        queue: asyncio.Queue[ServerSentEvent | None] = asyncio.Queue()
        lanes = Lanes(server_of)
        workers: dict[int, asyncio.Task[None]] = {}
        # Grafo dei compiti: quelli già finiti (ripresa) hanno il loro risultato.
        graph: TaskGraph[TeamTask] = TaskGraph()
        for i, task in enumerate(planned):
            graph.add(task.depends_on, result=results.get(i))
        results = graph.results
        failures: dict[int, BaseException] = {}
        finished_tasks: dict[int, TeamTask] = {}
        replanned = bool(state.get("replanned"))
        budget_hit: str | None = state.get("budget")

        def used_tokens() -> int:
            # Solo i modelli remoti costano: un modello locale rimanda la conversazione a ogni
            # passo (centinaia di migliaia di token, gratis) e resta limitato da tempo e passi.
            return sum(
                int((r.stats or {}).get("tokens_in") or 0)
                + int((r.stats or {}).get("tokens_out") or 0)
                for r in results.values()
                if (r.stats or {}).get("remote", True)
            )

        def used_cost() -> float:
            return sum(float((r.stats or {}).get("cost_usd") or 0) for r in results.values())

        run_limits = {"tokens": max_tokens, "minutes": max_minutes, "cost_usd": max_cost,
                      "tasks": max_tasks,
                      "attempts": get_settings().team_task_max_attempts}  # fmt: skip
        # Cloud senza limite (scelta dell'utente): i token del lavoro non lo fermano; restano
        # tempo, costo del lavoro e tetto di spesa del mese. Visto dal vivo: la revisione non è
        # partita per «token 450.406/400.000» con il cloud impostato senza limite.
        async with sessionmaker() as session:
            if (await load_options(session)).cloud_unlimited:
                run_limits["tokens"] = 0
        # Budget allargati dall'utente («Continua»): valgono anche se il lavoro riprende.
        run_limits.update(state.get("limits") or {})
        budget_ask: asyncio.Task[bool] | None = None
        budget_exceeded: Exceeded | None = None

        async def ask_run_budget(exceeded: Exceeded) -> bool:
            """Budget del lavoro esaurito: si chiede se continuare (i compiti in corso vanno
            avanti, i nuovi aspettano la risposta). Poi si sveglia il ciclo."""
            key = RUN_LIMIT_KEYS[exceeded.what]
            asked = utcnow()
            allow = await ask_budget(run_id, "run", queue.put, {
                **exceeded.as_dict(), "new_limit": extended(key, exceeded.limit),
            })  # fmt: skip
            await note_wait("budget", "tu", asked)
            await queue.put(None)
            return allow

        async def ask_task_budget(key: str, data: dict[str, Any]) -> bool:
            if state.get("unattended"):
                return False  # routine: nessuno può rispondere
            asked = utcnow()
            allow = await ask_budget(run_id, key, queue.put, data)
            await note_wait("budget", "tu", asked)
            return allow

        def usage() -> RunUsage:
            """Consumi del lavoro (registro): token e costo dei compiti finiti, tempo di questa
            esecuzione, compiti."""
            return RunUsage(
                tokens=used_tokens(), cost_usd=used_cost(),
                minutes=(utcnow() - session_started).total_seconds() / 60, tasks=len(planned),
            )  # fmt: skip

        def over_budget() -> Exceeded | None:
            return check_run(usage(), run_limits)

        async def publish_usage() -> ServerSentEvent:
            data = usage().as_dict(run_limits)
            await save_state(usage=data)
            return _event("usage", **data)

        async def check(index: int, ok: bool, note: str | None = None) -> ServerSentEvent:
            """Verifica della revisione con le prove: i comandi eseguiti nel lavoro."""
            conversations = [r.conversation_id for r in results.values() if r.conversation_id]
            async with sessionmaker() as session:
                runs = list(await session.scalars(
                    select(CommandRun)
                    .where(CommandRun.conversation_id.in_(conversations))
                    .order_by(CommandRun.created_at)
                )) if conversations else []  # fmt: skip
                verification = verify(ok, [Command(c.command, c.exit_code, c.status) for c in runs])
                if note:
                    verification.evidence.insert(0, note)
                executed = [c for c in runs if c.status in EXECUTED_COMMANDS]
                review_text = results[index].output or ""
                if not executed and (claim := CLAIMED_RUN.search(review_text)):
                    # La revisione cita verifiche mai partite (visto dal vivo: «validati con
                    # php -l», senza nessun comando eseguito).
                    verification.evidence.insert(
                        0, f"la revisione cita verifiche mai eseguite («{claim.group(0)}»)"
                    )
                row = await session.get(TeamTask, task_ids[index])
                assert row is not None
                # Chi ha rivisto con quale modello, rispetto agli autori (Q4).
                review_info = next(
                    (a["review"] for a in reversed(row.attempts or []) if a.get("review")), None
                )
                if review_info and row.model and row.model != review_info.get("reviewer_model"):
                    # Il modello scelto non è partito: conta quello che ha rivisto davvero.
                    authors = review_info.get("author_models") or []
                    # Perché non è partito: la prima salita del tentativo (es. credito finito).
                    why = next(
                        (str(e.get("reason") or "") for a in reversed(row.attempts or [])
                         for e in a.get("escalations") or []), ""
                    )  # fmt: skip
                    review_info = {
                        **review_info,
                        "chosen_model": review_info.get("reviewer_model"),
                        "reviewer_model": row.model,
                        "same_model": any(same_model(row.model, a) for a in authors),
                        "reason": f"{review_info.get('reason')}; il modello scelto non è partito"
                        + (f" ({why[:200]})" if why else "")
                        + f", ha rivisto {row.model}",
                        **({"failure": why[:400]} if why else {}),
                    }
                row.verification = {**verification.as_dict(),
                                    **({"review": review_info} if review_info else {})}  # fmt: skip
                await session.commit()
                results[index] = row
            checked = dict(row.verification or {})
            await save_state(verification=checked)
            return _event("verification", task_id=str(task_ids[index]), **checked)

        async def close_waiting(reason: str) -> list[ServerSentEvent]:
            """Budget esaurito: i compiti non ancora partiti si chiudono con il motivo."""
            events = []
            async with sessionmaker() as session:
                for i in graph.close_waiting():
                    row = await session.get(TeamTask, task_ids[i])
                    assert row is not None
                    row.status, row.output = "error", reason
                    graph.finish(i, row)
                    events.append(_event(
                        "task_done", task_id=str(task_ids[i]), status="error", output=reason,
                        model=None, stats=None, error=reason,
                    ))  # fmt: skip
                await session.commit()
            return events

        async def worker(index: int) -> None:
            previous = [results[d] for d in planned[index].depends_on if d in results]
            run = TaskRun(
                team, workspace, summary, request, planned[index], task_ids[index], previous,
                material, review=is_review(index, planned), consent=consent, overlay=overlay,
                run_id=run_id,
                actor_prefix=(f"routine {state.get('routine_name', '')} · "
                              if state.get("unattended") else ""),
                ask_budget=ask_task_budget,
                note_wait=note_wait,
            )  # fmt: skip
            try:
                # Il risultato entra nel grafo solo quando il ciclo principale lo elabora (con il
                # verdetto, se è una revisione): visto dal vivo, l'implementazione di un piano
                # bocciato partiva prima che il ciclo leggesse la bocciatura.
                finished_tasks[index] = await _run_task(
                    provider, sessionmaker, run, normalize, num_ctx, max_steps, queue.put,
                    lanes.lock_for,
                )  # fmt: skip
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 — riportato al ciclo principale
                failures[index] = exc
            # Segnale di fine: a questo punto il compito è in finished_tasks o in failures.
            await queue.put(None)

        async def add(tasks: list[PlannedTask]) -> list[ServerSentEvent]:
            tasks = tasks[: max(0, max_tasks - len(planned))]  # budget dei compiti
            if not tasks:
                return []
            planned.extend(tasks)
            ids = await store(tasks)
            for task in tasks:
                graph.add(task.depends_on)
            return [_event("task_added", task=_task_info(tid, t))
                    for tid, t in zip(ids, tasks, strict=True)]  # fmt: skip

        try:
            while True:
                while graph.waiting or workers or budget_ask is not None:
                    if budget_ask is not None and budget_ask.done():
                        assert budget_exceeded is not None
                        key = RUN_LIMIT_KEYS[budget_exceeded.what]
                        if budget_ask.result():
                            # «Continua»: il limite raddoppia e il lavoro va avanti.
                            run_limits[key] = extended(key, budget_exceeded.limit)
                            limits = {**(state.get("limits") or {}), key: run_limits[key]}
                            await save_state(limits=limits)
                            yield _event("budget_extended", level="Run", what=budget_exceeded.what,
                                         limit=run_limits[key])  # fmt: skip
                        else:
                            budget_hit = budget_exceeded.reason
                            await save_state(budget=budget_hit)
                            yield _event("budget", **budget_exceeded.as_dict(),
                                         max_tokens=run_limits["tokens"])  # fmt: skip
                        budget_ask, budget_exceeded = None, None
                    if (
                        budget_hit is None and budget_ask is None
                        and (exceeded := over_budget()) is not None
                    ):  # fmt: skip
                        if state.get("unattended"):
                            budget_hit = exceeded.reason  # routine: nessuno può rispondere
                            await save_state(budget=budget_hit)
                            yield _event("budget", **exceeded.as_dict(), max_tokens=max_tokens)
                        else:
                            budget_exceeded = exceeded
                            budget_ask = asyncio.create_task(ask_run_budget(exceeded))
                    if budget_hit is not None and graph.waiting:
                        for closed in await close_waiting(f"Non eseguito. {budget_hit}"):
                            yield closed
                    if budget_ask is None:  # in attesa della risposta non parte nessuno
                        for i in graph.ready():
                            workers[i] = asyncio.create_task(worker(i))
                    if not workers and budget_ask is None:
                        break  # dipendenze non soddisfacibili: non dovrebbe accadere
                    event = await queue.get()
                    if event is not None:
                        yield event
                        continue
                    for i in [i for i in workers if i in finished_tasks or i in failures]:
                        workers.pop(i)
                        if i in failures:
                            raise failures[i]
                        graph.finish(i, finished_tasks.pop(i))
                        yield await publish_usage()  # registro: consumi a ogni compito finito
                        verdict = (
                            review_verdict(results[i].output or "")
                            if is_review(i, planned) and results[i].status == "done"
                            else None
                        )
                        if verdict is None:
                            continue
                        ok, feedback = verdict
                        note = None
                        authors = [results[d] for d in planned[i].depends_on
                                   if d in results and edits(planned[d].agent)]  # fmt: skip
                        authors = [a for a in authors if claims_files(a.output or "")]
                        if (
                            ok
                            and authors
                            and not await proposed_files(sessionmaker, authors)
                            and not await withdrew(sessionmaker, authors)
                        ):
                            # Un OK su modifiche che non esistono non vale: decidono i fatti.
                            names = ", ".join(sorted({a.agent_name for a in authors}))
                            ok, feedback = False, NO_EDIT_FEEDBACK.format(names=names)
                            note = "nessuna modifica proposta dagli autori: l'OK non vale"
                        deps = [results[d] for d in planned[i].depends_on if d in results]
                        async with sessionmaker() as session:
                            broken = await broken_tests(
                                session, [t.conversation_id for t in deps if t.conversation_id],
                                workspace.root_path if workspace else None,
                            )  # fmt: skip
                        if broken:
                            # I test rotti tornano all'autore anche se il revisore ha detto OK.
                            ok, note = False, note or "i test del progetto falliscono"
                            feedback = f"{feedback}\n\n{TESTS_FEEDBACK}\n{broken}".strip()
                        yield _event("review", task_id=str(task_ids[i]), ok=ok,
                                     feedback=feedback, round=planned[i].round)  # fmt: skip
                        await save_state(last_review={
                            "agent": planned[i].agent.name, "ok": ok, "feedback": feedback[:2000],
                            "round": planned[i].round,
                        })  # fmt: skip
                        yield await check(i, ok, note)
                        if not ok and planned[i].round < MAX_REVIEW_ROUNDS:
                            if workspace is not None and overlay:
                                async with sessionmaker() as session:
                                    taken = await withdraw_requested(
                                        session, workspace, overlay, feedback
                                    )
                                    await session.commit()
                                    shown = [ProposalOut.model_validate(p) for p in taken]
                                for proposal in shown:
                                    yield _event("task_event", task_id=str(task_ids[i]),
                                                 event="proposal",
                                                 data=proposal.model_dump(mode="json"))  # fmt: skip
                                if shown:
                                    names = ", ".join(sorted({p.path for p in shown}))
                                    feedback += (
                                        f"\n\n(Già fatto dal sistema: ritirate {len(shown)} "
                                        f"modifiche in attesa su {names}. Non ritirarle di nuovo: "
                                        "parti da come sono ora i file.)"
                                    )
                            feedback += names_note(feedback, request)
                            first_new = len(planned)
                            for added in await add(review_round(i, planned, feedback)):
                                yield added
                            # Chi aspettava questa revisione (es. «implementa il piano») aspetta
                            # quella nuova: visto dal vivo, l'implementazione partiva su un piano
                            # bocciato, in parallelo alla sua correzione.
                            recheck = len(planned) - 1
                            for moved in graph.redirect(i, recheck, first_new):
                                after = graph.depends[moved]
                                planned[moved] = replace(planned[moved], depends_on=after)
                                await _save_depends(sessionmaker, task_ids[moved], after)
                                yield _event("task_waits", task_id=str(task_ids[moved]),
                                             depends_on=list(after))  # fmt: skip
                failed = [results[i] for i in sorted(results) if results[i].status == "error"]
                if replanned or not failed or budget_hit is not None:
                    break
                replanned = True
                await save_state(replanned=True)
                messages = replan_messages(
                    team, request, [results[i] for i in sorted(results)], unavailable,
                    await decisions(),
                )  # fmt: skip
                current = coordinator
                try:
                    extra_text, coordinator, _ = await write_plan(
                        provider, messages, current,
                        lambda current=current: second_coordinator(coordinators, current, scores),
                    )  # fmt: skip
                except ProviderError as exc:
                    # Il lavoro già fatto non si perde per un piano di riserva: si va alla sintesi.
                    log.warning("Ripianificazione del lavoro %s non riuscita: %s", run_id, exc)
                    break
                extra_notes, extra = parse_extra_tasks(
                    extra_text, team, len(planned), unavailable, request
                )
                yield _event("replan", notes=extra_notes, count=len(extra))
                if not extra:
                    break
                for added in await add(extra):
                    yield added
        finally:
            for running in workers.values():
                running.cancel()
        finished = graph.ordered()

        # 4. Sintesi del coordinatore.
        yield _event("phase", phase="summary")
        summary_request = request
        conflicts = await shared_files(sessionmaker, finished)
        if conflicts:
            await save_state(conflicts=conflicts)
            yield _event("conflicts", files=conflicts)
            summary_request += (
                "\n\n(Più agenti hanno proposto modifiche agli stessi file: "
                + ", ".join(c["path"] for c in conflicts)
                + ". Dillo nella sintesi: vanno applicate nell'ordine e controllate insieme.)"
            )
        if (last := state.get("last_review")) and not last.get("ok"):
            summary_request += (
                f"\n\n(Revisione finale di {last['agent']}: DA CORREGGERE — {last['feedback']}\n"
                "È il giudizio sui fatti: la sintesi lo rispetta e non presenta come fatto ciò "
                "che la revisione dice mancante o sbagliato.)"
            )
        if (checked := state.get("verification")) is not None:
            same = (checked.get("review") or {}).get("same_model")
            summary_request += (
                f"\n\n(Esito della verifica: {checked['label']}"
                + ("; revisione fatta con lo stesso modello dell'autore" if same else "")
                + (f"; prove: {'; '.join(checked['evidence'])}" if checked["evidence"] else "")
                + ". Dillo chiaramente nella sintesi: un risultato non verificato non è "
                "garantito.)"
            )
        else:
            summary_request += (
                "\n\n(Nessuna revisione ha controllato il lavoro: dillo nella sintesi.)"
            )
        if budget_hit is not None:
            summary_request += (f"\n\n(Il lavoro è stato fermato dal budget: {budget_hit}. "
                                "Dillo nella sintesi e indica cosa resta da fare.)")  # fmt: skip
        proposed = await proposed_files(sessionmaker, finished)
        pending = sum(f.endswith("(da approvare)") for files in proposed.values() for f in files)
        summary_request += (
            f"\n\n(Modifiche ai file da approvare: {pending}. L'utente le trova nelle schede "
            "degli agenti, con «Applica», e in Attività.)"
            if pending
            else "\n\n(Nessuna modifica ai file è in attesa di approvazione: non dire che ci "
            "sono modifiche da applicare.)"
        )
        summary_messages = [
            ChatMessage("system", summary_system(team)),
            ChatMessage(
                "user",
                summary_prompt(
                    summary_request,
                    finished,
                    proposed,
                    await proposed_diffs(sessionmaker, finished),
                    user_text=request,
                ),
            ),
        ]
        parts: list[str] = []
        editing_agents = {a.id for a in team.agents if edits(a)}
        editors = [t for t in finished if t.agent_id in editing_agents]
        no_edits = (
            workspace is not None and bool(editors)
            and not any(proposed.get(t.agent_name) for t in editors)
        )  # fmt: skip
        if no_edits:
            nothing = NO_EDIT_SUMMARY_EN if written_in(request) else NO_EDIT_SUMMARY
            parts.append(nothing)
            yield _event("summary_token", text=nothing)
        # Esito scritto dal codice, dai fatti: verdetto della revisione, cosa correggere,
        # modifiche vere, verifiche dichiarate ma mai eseguite. Il racconto viene dopo.
        if outcome := outcome_header(
            state, proposed, finished, skip_edits=no_edits, english=bool(written_in(request))
        ):
            parts.append(outcome)
            yield _event("summary_token", text=outcome)
        try:
            async for event in provider.chat_stream(
                coordinator.model, summary_messages, think=coordinator_think(coordinator),
                num_ctx=context_for(summary_messages, coordinator.context),
            ):  # fmt: skip
                if isinstance(event, TextDelta):
                    parts.append(event.text)
                    yield _event("summary_token", text=event.text)
        except ProviderError as exc:
            # La sintesi a parole non è venuta: il lavoro fatto non si perde. Restano l'esito
            # scritto dal codice, le schede degli agenti e le modifiche da approvare (visto dal
            # vivo: un lavoro di 25 minuti finito «errore» per la sola sintesi).
            log.warning("Sintesi del lavoro %s non riuscita: %s", run_id, exc)
            note = (f"\n\n> La sintesi del coordinatore non è riuscita ({exc}). Il lavoro fatto "
                    "resta: i risultati sono nelle schede degli agenti e le modifiche, se ci "
                    "sono, nel pannello «Modifiche».")  # fmt: skip
            parts.append(note)
            yield _event("summary_token", text=note)
        async with sessionmaker() as session:
            stored_run = await session.get(TeamRun, run_id)
            assert stored_run is not None
            stored_run.summary = "".join(parts)
            stored_run.status = "done"
            await session.commit()
        await report_to_chat(sessionmaker, run_id, "".join(parts), None)
        if jobs := get_jobs():
            jobs.schedule(run_titles.JOB, key="all", max_attempts=2)
        # 5. Consiglio sui modelli: solo dopo un lavoro scadente, dai fatti del lavoro.
        try:
            from app.services.team.advice import compute as compute_advice

            async with sessionmaker() as session:
                advice = await compute_advice(
                    session, run_id, await provider.list_models(), normalize
                )
        except Exception:  # un consiglio mancato non rovina un lavoro finito
            log.exception("Consiglio sui modelli non calcolato per il lavoro %s", run_id)
            advice = None
        if advice:
            await save_state(advice=advice)
            yield _event("advice", **advice)
        yield _event("done", run_id=str(run_id))
    except ProviderError as exc:
        await _finish(sessionmaker, run_id, "error", str(exc))  # avvisa anche la chat
        yield _event("error", message=str(exc))
    finally:
        _consents.pop(run_id, None)
        # Stop dell'utente: nessun compito resta «in corso». Spegnimento del processo: il
        # lavoro resta com'è e riparte all'avvio.
        if not shutting_down() and not planned_only:
            await asyncio.shield(_finish(sessionmaker, run_id, "stopped", None))


# Un agente che può modificare chiude senza aver proposto niente: spesso il modello racconta
# le modifiche invece di farle. Un richiamo, nella stessa conversazione.
# Una revisione senza la riga «ESITO» non decide niente: il giro finiva senza verdetto (visto dal
# vivo: bonsai chiudeva con «lo cerco nel contesto del form:»).
NO_VERDICT_NUDGE = (
    "Non hai scritto l'esito della revisione. Chiudi ora la risposta con una riga «ESITO: OK» se "
    "il lavoro va bene, oppure «ESITO: DA CORREGGERE — <cosa correggere, in modo preciso>»."
)
# Attese più brevi non si annotano; di un lavoro si tengono le ultime.
MIN_WAIT_MS = 500
MAX_WAITS = 200
NO_EDIT_STEP_UPS = 2  # gradini in più per chi ha raccontato le modifiche invece di proporle
NO_EDIT_NUDGE = (
    "Non hai chiamato propose_edit né create_file: nei file non è cambiato niente e l'utente "
    "non ha niente da approvare. Se il compito chiede modifiche, proponile ora con gli "
    "strumenti (rileggi le righe esatte con read_file prima di propose_edit), oppure, se non "
    "hai questi strumenti, scrivile come diff unificato in un blocco ```diff. Chiama ora uno "
    "strumento: non descrivere cosa farai, fallo. Se davvero non "
    "serve nessuna modifica, rispondi con la consegna e scrivi «File: nessuna modifica»."
)
TESTS_FEEDBACK = (
    "I test del progetto, eseguiti davvero con le modifiche proposte, falliscono. Per ogni "
    "test fallito confronta ciò che si aspetta con la richiesta originale: se la richiesta dice "
    "altro sbaglia il test, e si corregge solo quello lasciando stare il codice; se il test ha "
    "ragione si corregge il codice. Se manca una funzione simulata, aggiungila. Non togliere un "
    "test per farlo passare:"
)
NO_EDIT_FEEDBACK = (
    "{names} non ha proposto nessuna modifica ai file (nessuna chiamata a propose_edit o "
    "create_file): il lavoro descritto non esiste nei file. Proponi le modifiche con gli "
    "strumenti."
)
NO_EDIT_SUMMARY = (
    "> **Nessuna modifica proposta ai file in questo lavoro**: non c'è niente da approvare. "
    "Se qui sotto si parla di file modificati, non è avvenuto.\n\n"
)
NO_EDIT_SUMMARY_EN = (
    "> **No file changes proposed in this job**: there is nothing to approve. "
    "If the text below mentions changed files, it did not happen.\n\n"
)


log = logging.getLogger(__name__)

EXECUTION_BUDGET = "livello Execution"
EXECUTED_COMMANDS = ("done", "failed")
# Una revisione che dice di aver eseguito o validato con un comando.
CLAIMED_RUN = re.compile(
    r"(validat\w*|verificat\w*|eseguit\w*|lanciat\w*|passat\w*)[^.\n]{0,40}"
    r"\b(php -l|phpunit|pytest|npm (run )?test|jest|lint|test)\b"
    r"|\b(php -l|phpunit|pytest|npm test)\b[^.\n]{0,40}(nessun errore|passa|ok\b)",
    re.I,
)
CHECKS_NUDGE = (
    "Nella consegna dichiari delle verifiche, ma in questo lavoro non hai eseguito nessun "
    "comando: una verifica non eseguita non esiste. Se puoi, eseguile ora con run_command (test, "
    "lint, php -l…) e riporta l'esito vero; altrimenti scrivi «Verifiche: nessuna». Chiudi con "
    "la consegna."
)


# Le prime righe della sintesi: in italiano, o in inglese per le richieste in altre lingue.
OUTCOME = {
    "review": ("Esito della revisione", "Review outcome"),
    "fix": ("Da correggere", "To fix"),
    "changes": ("Modifiche proposte", "Proposed changes"),
    "apply": ("; si approvano nel pannello «Modifiche».", "; approve them in the “Changes” panel."),
    "none": ("nessuna.", "none."),
    "to_approve": ("(da approvare)", "(to approve)"),
    "never_run": (
        "Attenzione: la revisione cita verifiche che nessuno ha eseguito.",
        "Warning: the review mentions checks that nobody ran.",
    ),
    "missing": ("File citati che non esistono", "Files mentioned that do not exist"),
    "unverified": ("Verifiche dichiarate ma non eseguite", "Checks claimed but not run"),
    "no_command": ("(nessun comando è partito).", "(no command was started)."),
}


def outcome_header(
    state: dict[str, Any],
    proposed: dict[str, list[str]],
    finished: list[TeamTask],
    *,
    skip_edits: bool = False,
    english: bool = False,
) -> str:
    """Le prime righe della sintesi, scritte dal codice: non le può cambiare il modello."""
    checked = state.get("verification")
    if not checked:
        return ""
    say = {key: pair[english] for key, pair in OUTCOME.items()}
    label = LABELS_EN.get(checked["status"], checked["label"]) if english else checked["label"]
    lines = [f"> **{say['review']}: {label}**"]
    last = state.get("last_review") or {}
    if last and not last.get("ok") and last.get("feedback"):
        feedback = " ".join(str(last["feedback"]).split())
        lines.append(f"> {say['fix']} ({last.get('agent')}): {feedback[:600]}"
                     + ("…" if len(feedback) > 600 else ""))  # fmt: skip
    if not skip_edits:
        files = [f for names in proposed.values() for f in names]
        shown = ", ".join(files[:6]).replace(OUTCOME["to_approve"][0], say["to_approve"])
        lines.append(
            f"> {say['changes']}: {len(files)} — {shown}"
            + (" …" if len(files) > 6 else "") + say["apply"]
            if files else f"> {say['changes']}: {say['none']}"
        )  # fmt: skip
    if any(str(e).startswith("la revisione cita verifiche mai eseguite")
           for e in checked.get("evidence") or []):  # fmt: skip
        lines.append(f"> {say['never_run']}")
    missing: dict[str, list[Any]] = {
        t.agent_name: list((t.handoff or {}).get("missing_files") or []) for t in finished
        if (t.handoff or {}).get("missing_files")
    }  # fmt: skip
    if missing:
        lines.append(f"> {say['missing']}: " + "; ".join(
            f"{agent} ({', '.join(map(str, files[:4]))})" for agent, files in missing.items()
        ) + ".")  # fmt: skip
    unverified = sorted(
        {t.agent_name for t in finished if (t.handoff or {}).get("checks_unverified")}
    )
    if unverified:
        lines.append(f"> {say['unverified']}: {', '.join(unverified)} {say['no_command']}")
    return "\n".join(lines) + "\n\n"


def claimed_checks(output: str) -> bool:
    """La consegna dichiara verifiche (non «nessuna»)."""
    return bool((parse_handoff(output) or {}).get("checks"))


CONTINUE_PROMPT = (
    "Il budget di questo giro è stato allargato: continua il compito da dove eri rimasto, senza "
    "rifare quello che hai già fatto (le tue proposte ci sono già), e chiudi con la consegna."
)


def doubled(limits: Limits) -> str:
    return f"{limits.max_tokens * 2:,} token, {limits.max_minutes * 2} min".replace(",", ".")


# Che cosa è finito (Exceeded.what) → chiave del limite del lavoro.
RUN_LIMIT_KEYS = {"token": "tokens", "tempo": "minutes", "costo": "cost_usd", "compiti": "tasks"}


def extended(key: str, limit: float) -> float:
    """Il limite dopo «Continua»: il doppio (i compiti: lo stesso numero in più)."""
    return limit * 2 if key != "cost_usd" else round(limit * 2, 2)


async def _save_depends(
    sessionmaker: async_sessionmaker[AsyncSession], task_id: uuid.UUID, depends: tuple[int, ...]
) -> None:
    async with sessionmaker() as session:
        row = await session.get(TeamTask, task_id)
        if row is not None:
            row.depends_on = list(depends)
            await session.commit()


def correction_ladder(ladder: list[Rung]) -> list[Rung]:
    """Giro di correzioni dopo una bocciatura: parte il gradino più forte disponibile (il cloud
    solo se permesso: la scala arriva già filtrata); gli altri restano di riserva, dal più forte
    in giù, se quello non risponde (credito finito, non raggiungibile)."""
    return ladder[::-1] if len(ladder) > 1 else ladder


def usable_rungs(ladder: list[Rung]) -> list[Rung]:
    """La scala senza i modelli in errore poco fa (piano, limite, servizio): un giro di
    correzioni non deve ripartire da un gradino che si sa già che non risponde. Se non resta
    niente la scala resta com'è."""
    from app.runtime import model_health

    kept = [r for r in ladder if model_health.blocked(r.model) is None]
    return kept or ladder


def from_rung(ladder: list[Rung], model: str | None, think: bool = False) -> list[Rung]:
    """La scala dal gradino `model` (con o senza ragionamento) in su, se è nella scala; se non
    c'è (è più in basso, o fuori scala) la scala resta com'è."""
    if not model:
        return ladder
    for wanted in ((model, think), (model, not think)):
        for i, rung in enumerate(ladder):
            if (rung.model, bool(rung.think)) == wanted:
                return ladder[i:]
    return ladder


def claims_files(output: str) -> bool:
    """La consegna elenca dei file: per chi può modificare, senza proposte è un racconto."""
    handoff = parse_handoff(output) or {}
    return bool(handoff.get("files"))


DIFF_EXCERPT_LINES = 60


async def proposed_diffs(
    sessionmaker: async_sessionmaker[AsyncSession], finished: list[TeamTask]
) -> dict[str, str]:
    """Per agente, un estratto dei diff proposti davvero: la sintesi descrive questi, non il
    racconto (visto dal vivo: «esc_textarea per Note» e un calcolo «in minuti» mai scritti)."""
    by_conversation = {t.conversation_id: t.agent_name for t in finished if t.conversation_id}
    if not by_conversation:
        return {}
    out: dict[str, list[str]] = defaultdict(list)
    async with sessionmaker() as session:
        for p in await session.scalars(
            select(EditProposal)
            .where(EditProposal.conversation_id.in_(list(by_conversation)))
            .order_by(EditProposal.created_at)
        ):
            agent = by_conversation.get(p.conversation_id) if p.conversation_id else None
            if agent is None:
                continue
            changed = [
                line for line in p.diff.splitlines()
                if line.startswith(("+", "-", "@@")) and not line.startswith(("+++", "---"))
            ]  # fmt: skip
            excerpt = "\n".join(changed[:DIFF_EXCERPT_LINES])
            more = len(changed) - DIFF_EXCERPT_LINES
            tail = f"\n[… altre {more} righe]" if more > 0 else ""
            out[agent].append(f"--- {p.path}\n{excerpt}{tail}")
    return {agent: "\n".join(parts) for agent, parts in out.items()}


async def run_conversations(session: AsyncSession, run_id: uuid.UUID | None) -> list[uuid.UUID]:
    """Le conversazioni di tutti i compiti del lavoro."""
    if run_id is None:
        return []
    rows = await session.scalars(select(TeamTask.conversation_id).where(TeamTask.run_id == run_id))
    return [c for c in rows if c]


async def withdrew(
    sessionmaker: async_sessionmaker[AsyncSession], finished: list[TeamTask]
) -> bool:
    """Un giro di correzione può limitarsi a ritirare una proposta: è lavoro fatto davvero."""
    conversations = [t.conversation_id for t in finished if t.conversation_id]
    async with sessionmaker() as session:
        results = await session.scalars(
            select(Message.content).where(
                Message.conversation_id.in_(conversations), Message.tool_name == "withdraw_edit"
            )
        )
        return any(not content.startswith("ERRORE") for content in results)


STATUS_LABELS = {"pending": "da approvare", "applied": "applicata", "rejected": "rifiutata",
                 "reverted": "annullata"}  # fmt: skip


async def proposed_files(
    sessionmaker: async_sessionmaker[AsyncSession], finished: list[TeamTask]
) -> dict[str, list[str]]:
    """Per agente, le modifiche registrate davvero nel lavoro, con il loro stato: la sintesi
    parla di queste, non del racconto degli agenti."""
    by_conversation = {t.conversation_id: t.agent_name for t in finished if t.conversation_id}
    if not by_conversation:
        return {}
    out: dict[str, list[str]] = defaultdict(list)
    async with sessionmaker() as session:
        for p in await session.scalars(
            select(EditProposal)
            .where(EditProposal.conversation_id.in_(list(by_conversation)))
            .order_by(EditProposal.created_at)
        ):
            if p.conversation_id is not None and (agent := by_conversation.get(p.conversation_id)):
                out[agent].append(f"{p.path} ({STATUS_LABELS.get(p.status, p.status)})")
    return dict(out)


async def shared_files(
    sessionmaker: async_sessionmaker[AsyncSession], finished: list[TeamTask]
) -> list[dict[str, Any]]:
    """File con proposte di più compiti dello stesso lavoro (possibili conflitti)."""
    by_conversation: dict[uuid.UUID | None, str] = {
        t.conversation_id: t.agent_name for t in finished if t.conversation_id
    }
    if not by_conversation:
        return []
    async with sessionmaker() as session:
        proposals = await session.scalars(
            select(EditProposal).where(
                EditProposal.conversation_id.in_([c for c in by_conversation if c]),
                EditProposal.status.in_(("pending", "applied")),
            )
        )
        agents: dict[str, set[str]] = defaultdict(set)
        for p in proposals:
            if (agent := by_conversation.get(p.conversation_id)) is not None:
                agents[p.path].add(agent)
    return [
        {"path": path, "agents": sorted(names)}
        for path, names in sorted(agents.items())
        if len(names) > 1
    ]


async def report_to_chat(
    sessionmaker: async_sessionmaker[AsyncSession],
    run_id: uuid.UUID,
    summary: str,
    error: str | None,
) -> None:
    """Lavoro affidato da una chat: la sintesi (o perché non c'è) torna in quella chat, una volta
    per ogni conclusione (finito, fermato, in errore)."""
    async with sessionmaker() as session:
        run = await session.get(TeamRun, run_id)
        chat = (run.state or {}).get("chat") if run is not None else None
        if run is None or not chat:
            return
        team_id = run.team_id
        if await session.get(Conversation, uuid.UUID(chat)) is None:
            return  # chat eliminata nel frattempo
        text = (
            summary.strip() or f"Il tavolo non ha concluso il lavoro: {error or 'nessuna sintesi'}."
        )
        link = f"[Apri il lavoro](/team?team={team_id}&run={run_id})"
        session.add(Message(
            conversation_id=uuid.UUID(chat), role="assistant", model="tavolo",
            content=f"**Dal tavolo**\n\n{text}\n\n{link}",
            request_id=run_id.hex[:16],
        ))  # fmt: skip
        conversation = await session.get(Conversation, uuid.UUID(chat))
        if conversation is not None:
            conversation.updated_at = utcnow()
        await session.commit()


async def _finish(
    sessionmaker: async_sessionmaker[AsyncSession],
    run_id: uuid.UUID,
    status: str,
    error: str | None,
) -> None:
    async with sessionmaker() as session:
        run = await session.get(TeamRun, run_id)
        changed = run is not None and run.status == "running"
        if run is not None and changed:
            run.status = status
            run.error = error
            run.state = _with_timings(run.state, wall_s=_seconds_since(run.created_at))
        open_tasks = await session.scalars(
            select(TeamTask).where(
                TeamTask.run_id == run_id, TeamTask.status.in_(("pending", "running"))
            )
        )
        for task in open_tasks:
            task.status = "error"
            task.output = task.output or (error or "Interrotto")
            task.attempts = [
                {**a, "status": "stopped", "finished_at": utcnow().isoformat()}
                if a.get("status") == "running"
                else a
                for a in task.attempts or []
            ]
        await session.commit()
    if changed:
        # Lavoro affidato da una chat: anche se si ferma o fallisce, la chat lo viene a sapere.
        reason = error or ("il lavoro è stato fermato prima della fine" if status == "stopped"
                           else status)  # fmt: skip
        await report_to_chat(sessionmaker, run_id, "", reason)


def _seconds_since(moment: datetime) -> float:
    now = utcnow()
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=now.tzinfo)
    return round((now - moment).total_seconds(), 1)


def _with_timings(state: dict[str, Any] | None, **values: float) -> dict[str, Any]:
    """Dove va il tempo di un lavoro: pianificazione e durata totale (i compiti hanno le loro)."""
    state = dict(state or {})
    state["timings"] = {**(state.get("timings") or {}), **values}
    return state


async def _seat_chosen(session: AsyncSession, planned: list[PlannedTask]) -> list[str]:
    """Il coordinatore ha scelto agenti a riposo: tornano al tavolo. Ne torna l'elenco dei nomi."""
    resting = {t.agent.id: t.agent for t in planned if t.agent.seated is False}
    for agent_id, agent in resting.items():
        stored = await session.get(TeamAgent, agent_id)
        if stored is not None:
            stored.seated = True
            stored.on_call = False
        agent.seated = True
        agent.on_call = False
    return [a.name for a in resting.values()]


async def _has_git(workspace: Workspace | None) -> bool:
    """Il workspace è un repository git (senza workspace non c'è niente da escludere)."""
    if workspace is None:
        return True
    from app.workspace import git

    return await asyncio.to_thread(git.is_repo, workspace.root_path)


# Un controllo non deve girare in tondo: oltre questi passi si risponde con quello che si ha.
REVIEW_MAX_STEPS = 14

Emit = Callable[[ServerSentEvent], Awaitable[None]]


@dataclass
class TaskRun:
    """Tutto ciò che serve a un compito oltre al provider."""

    team: Team
    workspace: Workspace | None
    summary: files.ProjectSummary | None
    request: str
    task: PlannedTask
    task_id: uuid.UUID
    previous: list[TeamTask]
    material: TableMaterial | None = None
    review: bool = False
    # L'utente ha permesso il cloud per questa esecuzione (anche per le scalate Auto).
    consent: bool = False
    overlay: dict[str, str] | None = None
    run_id: uuid.UUID | None = None  # lavoro del tavolo: lega le azioni nel registro
    # «routine X · »: nessuno davanti allo schermo, ciò che va confermato non parte.
    actor_prefix: str = ""
    # Budget del compito o del giro esaurito: chiede all'utente se continuare.
    ask_budget: Callable[[str, dict[str, Any]], Awaitable[bool]] | None = None
    note_wait: Callable[[str, str, datetime], Awaitable[None]] | None = None


async def _run_task(
    provider: ModelProvider,
    sessionmaker: async_sessionmaker[AsyncSession],
    run: TaskRun,
    normalize: Callable[[str], str],
    num_ctx: int | None,
    max_steps: int,
    emit: Emit,
    lock_for: Callable[[Rung], asyncio.Lock | None] = lambda rung: None,
) -> TeamTask:
    """Esegue un compito e ne emette gli eventi; restituisce la riga aggiornata."""
    team, workspace, task, task_id = run.team, run.workspace, run.task, run.task_id
    material = run.material or TableMaterial([])

    execution = uuid.uuid4().hex

    async def finish(  # noqa: ANN202
        status: str, output: str, model: str | None, stats: Any, error: str | None,
        escalations: list[dict[str, Any]] | None = None,
    ):  # fmt: skip
        async with sessionmaker() as session:
            row = await session.get(TeamTask, task_id)
            assert row is not None
            row.status, row.output, row.model, row.stats = status, output, model, stats
            if status == "done" and not run.review:
                handoff = parse_handoff(output)
                if handoff and handoff.get("checks") and row.conversation_id:
                    ran = await session.scalar(
                        select(func.count()).select_from(CommandRun).where(
                            CommandRun.conversation_id == row.conversation_id,
                            CommandRun.status.in_(EXECUTED_COMMANDS),
                        )
                    )  # fmt: skip
                    if not ran:
                        # Dichiarate ma mai eseguite: chi viene dopo e la sintesi lo sanno.
                        claimed = handoff["checks"]
                        handoff = {
                            **handoff, "checks_unverified": True,
                            "checks": f"dichiarate ma non eseguite («{claimed}»)",
                        }  # fmt: skip
                if handoff and handoff.get("files") and workspace is not None:
                    # File citati che non esistono (né su disco né tra le proposte del lavoro):
                    # visto dal vivo, «views/form.php» e «js/italyparking.js» inventati.
                    proposed_paths = set(run.overlay or {}) | {
                        p.path for p in await session.scalars(
                            select(EditProposal).where(
                                EditProposal.conversation_id == row.conversation_id
                            )
                        )
                    }  # fmt: skip
                    missing = [
                        f for f in handoff["files"]  # type: ignore[union-attr]
                        if str(f) not in proposed_paths
                        and not (Path(workspace.root_path) / str(f).lstrip("/")).exists()
                    ]  # fmt: skip
                    if missing:
                        handoff = {**handoff, "missing_files": missing}
                row.handoff = handoff
            spent = {k: (stats or {}).get(k) for k in ("tokens_in", "tokens_out", "cost_usd",
                                                         "duration_ms")}  # fmt: skip
            # Un tentativo in errore non ha statistiche del modello: resta almeno il tempo
            # passato, per vedere dove va (attese, timeout, scala percorsa a vuoto).
            now = utcnow()
            begun = next(
                (a.get("started_at") for a in row.attempts or []
                 if a.get("execution") == execution), None,
            )  # fmt: skip
            if begun and not spent["duration_ms"]:
                with contextlib.suppress(ValueError, TypeError):
                    spent["duration_ms"] = int(
                        (now - datetime.fromisoformat(str(begun))).total_seconds() * 1000
                    )
            row.attempts = [
                {**a, "status": status, "model": model, "finished_at": now.isoformat(),
                 "usage": spent, **({"escalations": escalations} if escalations else {})}
                if a.get("execution") == execution
                else a
                for a in row.attempts or []
            ]  # fmt: skip
            await session.commit()
        await emit(_event("task_done", task_id=str(task_id), status=status, output=output,
                          model=model, stats=stats, error=error))  # fmt: skip
        return row

    # Budget del compito (Q3): al massimo N tentativi complessivi. Le riprese tecniche dopo un
    # riavvio («interrupted») continuano lo stesso tentativo e non contano.
    async with sessionmaker() as session:
        current = await session.get(TeamTask, task_id)
        previous_attempts = list(current.attempts or []) if current else []
    from app.config import get_settings

    if (
        exceeded := check_task(previous_attempts, get_settings().team_task_max_attempts)
    ) is not None and not (
        # Tentativi finiti: l'utente può concederne un altro.
        run.ask_budget is not None
        and await run.ask_budget(
            f"task:{task_id}",
            {
                **exceeded.as_dict(),
                "task_id": str(task_id),
                "agent": task.agent.name,
                "new_limit": exceeded.limit + 1,
            },
        )  # fmt: skip
    ):
        await emit(_event("budget", task_id=str(task_id), **exceeded.as_dict()))
        return await finish("error", exceeded.reason, None, None, exceeded.reason)

    models = await provider.list_models()
    async with sessionmaker() as session:
        try:
            ladder = await agent_ladder(session, task.agent, models, workspace, normalize)
        except HTTPException as exc:
            return await finish("error", str(exc.detail), None, None, str(exc.detail))
        if not run.consent:
            local = [r for r in ladder if not r.remote]
            if not local:
                message = (f"{task.agent.name} usa solo modelli cloud e il cloud non è stato "
                           "permesso per questa esecuzione.")  # fmt: skip
                return await finish("error", message, None, None, message)
            ladder = local
        # Revisione indipendente (Q4): modello diverso dall'autore se privacy, capacità e budget
        # lo permettono (i candidati arrivano già filtrati dalla scala e dal consenso).
        reviewer: ReviewerChoice | None = None
        if run.review:
            setting = team.review_model or AUTO_DIFFERENT
            candidates = ladder
            if setting != AGENT:
                try:
                    candidates = await resolve_ladder(
                        session, AUTO if setting == AUTO_DIFFERENT else normalize(setting),
                        models, workspace, normalize=normalize,
                        needs_tools=workspace is not None or profile_of(task.agent.profile).web,
                    )  # fmt: skip
                except HTTPException:
                    candidates = ladder  # modello scelto non usabile qui: quello dell'agente
                if not run.consent:
                    candidates = [r for r in candidates if not r.remote] or ladder
            from app.runtime import model_health

            reviewer = choose_reviewer(
                candidates, [t.model for t in run.previous if t.model], setting,
                unavailable=lambda rung: model_health.blocked(rung.model) is not None,
            )  # fmt: skip
            ladder = reviewer.ladder or ladder
        skip_review: str | None = None
        rewritten: list[str] = []
        absent = missing_names(run.request, run.overlay) if run.review else []
        ignored: list[str] = []
        buried: list[str] = []
        if run.review and workspace is not None:
            if workspace.root_path:
                ignored = await asyncio.to_thread(
                    ignored_classes, run.request, workspace.root_path, dict(run.overlay or {})
                )
            buried = await asyncio.to_thread(
                buried_functions, run.request, workspace.root_path, dict(run.overlay or {})
            )
            if workspace.root_path and not hybrid.ASKS_TESTS.search(run.request):
                rewritten = await asyncio.to_thread(
                    hybrid.rewritten_tests, workspace.root_path, dict(run.overlay or {})
                )
            if rewritten:
                await emit(_event("task_event", task_id=str(task_id), event="notice", data={
                    "text": f"Test esistenti riscritti ({', '.join(rewritten)}): la revisione "
                    "li confronta con la richiesta e il README.",
                }))  # fmt: skip
            # Prima della revisione, le verifiche che non chiedono niente a nessuno: la sintassi
            # dei file PHP proposti, eseguita davvero nella sandbox (prova per chi rivede).
            authors = [t.conversation_id for t in run.previous if t.conversation_id]
            checked = await lint_php(
                session, workspace, authors, run.overlay, authors[-1] if authors else None
            )
            if checked is not None:
                await emit(_event("task_event", task_id=str(task_id), event="notice", data={
                    "text": f"Verifica automatica: {checked.command} → "
                    + ("nessun errore di sintassi" if checked.ok else "errori di sintassi"),
                }))  # fmt: skip
            # Poi, se è un plugin WordPress e la sintassi va, la prova vera: il plugin in un
            # WordPress usa e getta, prima e dopo le modifiche (contano i problemi nuovi).
            if checked is None or checked.ok:
                # Contano le modifiche di tutto il lavoro: se l'ultimo giro non propone niente i
                # test rotti restano rotti (visto dal vivo: approvato con 4 test falliti).
                tests = await project_tests(
                    session, workspace, await run_conversations(session, run.run_id) or authors,
                    run.overlay, authors[-1] if authors else None,
                )  # fmt: skip
                for test in tests:
                    await emit(_event("task_event", task_id=str(task_id), event="notice", data={
                        "text": f"Test del progetto: {test.command} → "
                        + ("passa" if test.ok else "fallisce con le modifiche"),
                    }))  # fmt: skip
                smoke = await wordpress_smoke(
                    session, workspace, authors, run.overlay, authors[-1] if authors else None
                )
                if smoke is not None:
                    await emit(_event("task_event", task_id=str(task_id), event="notice", data={
                        "text": "Prova in WordPress: " + (
                            "nessun problema nuovo con le modifiche" if smoke.ok
                            else "problemi nuovi con le modifiche (li vede chi rivede)"
                        ),
                    }))  # fmt: skip
                ran = [*tests, *([smoke] if smoke else [])]
                skip_review = hybrid.review_not_needed(
                    run.request, [t.stats for t in run.previous], [c.ok for c in ran], bool(ran),
                    list(run.overlay or {}), rewritten,
                )  # fmt: skip
        if skip_review and not absent and not ignored and not buried:
            await emit(_event("task_start", task_id=str(task_id), agent=task.agent.name,
                              remote=False))  # fmt: skip
            return await finish("done", skip_review, None, None, None)
        current = await session.get(TeamTask, task_id)
        prompt = task_prompt(
            run.request, task, run.previous,
            material.for_task(f"{run.request}\n{task.instruction}", material_budget(ladder[0])),
            review=run.review,
            commands_run=await commands_of(session, run.previous, tail_lines=15 if run.review
                                           else 3),
            artifacts=await artifacts_of(session, run.previous) if run.review else None,
            rewritten=rewritten,
            absent=absent,
            ignored=ignored,
            buried=buried,
            resume=await previous_attempt(session, current.attempts if current else None),
            act=workspace is not None,
        )  # fmt: skip
        conversation = Conversation(
            title=f"{task.agent.name}: {run.request[:60]}", model=task.agent.model,
            workspace_id=workspace.id if workspace else None, kind="team",
        )  # fmt: skip
        session.add(conversation)
        await session.flush()
        session.add(Message(conversation_id=conversation.id, role="user", content=prompt,
                            request_id=run.run_id.hex[:16] if run.run_id else ""))  # fmt: skip
        row = await session.get(TeamTask, task_id)
        assert row is not None
        row.conversation_id = conversation.id
        interrupted = next(
            (a for a in reversed(row.attempts or []) if a.get("status") == "interrupted"), None
        )
        row.attempts = [*(row.attempts or []), {
            "execution": execution, "conversation_id": str(conversation.id),
            "started_at": utcnow().isoformat(), "status": "running", "model": None,
            # Ripresa tecnica dopo un riavvio: continua quel tentativo, non ne consuma uno.
            **({"continues": interrupted["execution"]} if interrupted else {}),
            # Revisione: modelli dell'autore e del revisore, e se coincidono (Q4).
            **({"review": reviewer.as_dict()} if reviewer else {}),
        }]  # fmt: skip
        await session.commit()
        conversation_id = conversation.id

        web_enabled = (await web_settings(session)).get("provider", "none") != "none"
        # Capacità dell'agente: profilo di base + permesso, poi il contesto del compito (Q1).
        granted = capabilities.resolve(
            mode="agent", profile=task.agent.profile, can_edit=task.agent.can_edit,
            workspace=workspace is not None, web_enabled=web_enabled,
        )  # fmt: skip
        allowed = capabilities.for_request(
            capabilities.tools_for(granted, git=await _has_git(workspace)),
            f"{run.request}\n{task.instruction}",
        )
        can_edit = "edit" in granted
        offered = {t.name for t in allowed}
        notes: list[str] = []
        if workspace is not None:
            if not can_edit:
                notes.append("Non hai strumenti per modificare i file: se servono modifiche, "
                             "descrivile o mostrale come diff nella risposta.")  # fmt: skip
            if run.overlay:
                notes.append("I file che leggi includono le modifiche già proposte dai colleghi "
                             "in questo lavoro (non ancora approvate).")  # fmt: skip
        # Specialista dell'agente (note curate) e progetto (convenzioni, documenti pertinenti):
        # le istruzioni dello specialista sono già nell'intestazione dell'agente.
        assignment = best_specialist(
            task.agent.profile, workspace, list(run.summary.stack) if run.summary else [],
            task.instruction,
        )  # fmt: skip
        agent_spec = assignment.specialist
        identity = ""
        if assignment.chosen and agent_spec is not None:
            # Scelto per il compito: le sue istruzioni non sono nell'intestazione dell'agente.
            from app.agents.specialists import select_skills, skills_block

            identity = f"Per questo compito lavori come {agent_spec.name}.\n" + "\n\n".join(
                p for p in (agent_spec.instructions, skills_block(
                    agent_spec, select_skills(agent_spec, task.instruction, offered)
                )) if p
            )  # fmt: skip
        built = await build_context(
            session,
            workspace=workspace,
            request=task.instruction,
            tools=allowed,
            summary=run.summary,
            header=agent_header(task.agent, task.section, team, task.instruction, offered),
            notes=tuple(notes),
            mcp="mcp" in granted,
            # Senza workspace e senza strumenti propri (solo MCP): un modello senza strumenti
            # risponde comunque.
            tools_optional=workspace is None and not allowed,
            specialist=agent_spec,
            identity=identity,
            offered=offered,
            # Memoria a lungo termine dell'agente (Q2): profilo e ricordi pertinenti al compito,
            # isolati per workspace; niente conversazioni passate al tavolo (Q2-a).
            memory=MemoryQuery(
                conversation_id, f"{run.request}\n\n{task.instruction}", ladder[0], mode="team"
            ),
        )
        # Fonti del contesto di questo tentativo: memoria, colleghi da cui dipende, documenti.
        sources = {
            **(built.memory or {}),
            "previous": [{"task_id": str(t.id), "agent": t.agent_name,
                          "handoff": bool(t.handoff)} for t in run.previous],
            "documents": [label for label, _ in material.items],
        }  # fmt: skip
        row = await session.get(TeamTask, task_id)
        assert row is not None
        row.attempts = [
            {**a, "context": sources} if a.get("execution") == execution else a
            for a in row.attempts or []
        ]
        await session.commit()

        auto = normalize(task.agent.model) == AUTO
        # Revisione con più candidati: se il modello scelto non parte (non si carica, errore del
        # provider) si passa al candidato successivo, come in Auto, invece di fallire.
        if reviewer is not None and len(ladder) > 1:
            auto = True
        # Le immagini allegate vanno solo ai modelli che le vedono; gli altri ne leggono il nome.
        images = (
            tuple(image_part(a) for a in material.images)
            if "vision" in ladder[0].capabilities
            else ()
        )
        history = [ChatMessage("user", prompt, images=images)]
        verify = False
        if auto and reviewer is None:  # il revisore parte dal modello scelto per la revisione
            choice = await choose_models(
                session, ladder, history, built.system, built.tools, task.instruction, models,
                specialist=agent_spec, normalize=normalize, consent=run.consent,
            )  # fmt: skip
            ladder, verify = choice.ladder, choice.verify
            # Chi l'utente ha tolto dalla scrittura del codice non riceve compiti di modifica.
            if can_edit and not run.review:
                ladder = writer_policy.allowed(ladder, (await writer_policy.load(session)).excluded)
            # Partenza fissata per l'agente (impostazione o consiglio applicato): da lì in su.
            if task.agent.auto_start:
                model, _, think = normalize(task.agent.auto_start).partition("+")
                ladder = from_rung(ladder, model, think == "think")
            # Nello stesso lavoro l'agente è già dovuto salire di modello (giro di correzioni,
            # nuovo compito): riparte da lì, non dal gradino che non ce l'aveva fatta.
            if run.run_id is not None:
                reached = await session.scalar(
                    select(TeamTask)
                    .where(TeamTask.run_id == run.run_id, TeamTask.agent_id == task.agent.id,
                           TeamTask.id != task_id, TeamTask.model.is_not(None))
                    .order_by(TeamTask.position.desc())
                    .limit(1)
                )  # fmt: skip
                if reached is not None:
                    ladder = from_rung(
                        ladder, reached.model, bool((reached.stats or {}).get("think"))
                    )
                # Giro di correzioni: la revisione ha bocciato il lavoro fatto con quel modello.
                # Si riparte dal gradino più forte (visto dal vivo: salendo di un gradino a giro,
                # i due giri finivano su qwen3 senza mai arrivare al modello che ce la faceva).
                if task.round:
                    ladder = correction_ladder(usable_rungs(ladder))
    prepared = PreparedChat(
        conversation_id, history, True, ladder, auto=auto,
        workspace_id=workspace.id if workspace else None, system=built.system,
        tools=built.tools, workspace_root=workspace.root_path if workspace else None,
        agent_system=built.agent_system, request=task.origin or task.instruction,
        auto_start=rung_key(ladder[0]) if auto else None,
        remote_ok=run.consent, verify=verify, overlay=run.overlay,
        tools_optional=built.tools_optional,
        actor=f"{run.actor_prefix}agente {task.agent.name}",
        idempotency_scope=f"{run.run_id}:{task_id}" if run.run_id else "",
        execution_id=execution,
        specialist=built.specialist, skills=built.skills,
        request_id=(run.run_id.hex[:16] if run.run_id else uuid.uuid4().hex[:16]),
        context=sources,
    )  # fmt: skip
    remote = ladder[0].remote

    async def nudge(
        first: AgentResult,
        limits: Limits,
        forward: Callable[[ServerSentEvent], Awaitable[None]],
        message: str = NO_EDIT_NUDGE,
        step_up: bool = False,
    ) -> AgentResult:
        """Un giro in più nella stessa conversazione: chi può modificare ha chiuso senza
        proporre niente (di solito racconta le modifiche invece di farle)."""
        async with sessionmaker() as session:
            session.add(Message(conversation_id=conversation_id, role="user",
                                content=message, request_id=prepared.request_id))  # fmt: skip
            await session.commit()
            rows = list(await session.scalars(
                select(Message).where(Message.conversation_id == conversation_id)
                .order_by(Message.created_at)
            ))  # fmt: skip
        await emit(_event("task_event", task_id=str(task_id), event="nudge",
                          data={"text": message}))  # fmt: skip
        # Si continua dal modello su cui il compito si è fermato (Auto può essere già salito):
        # ripartire dal primo gradino rimanderebbe il richiamo al modello che non ce l'ha fatta.
        think = bool((first.stats or {}).get("think"))
        ladder = from_rung(prepared.ladder, first.model, think)
        if step_up:
            ladder = ladder[1:]  # chi non ce l'ha fatta nemmeno dopo il richiamo non è richiamato
            if not ladder:
                return first
        again = await run_agent(
            provider, sessionmaker,
            replace(prepared, history=[to_chat_message(m) for m in rows], ladder=ladder,
                    auto_start=rung_key(ladder[0]) if prepared.auto else None),
            limits, forward,
        )  # fmt: skip
        if not again.ok:
            return first  # il richiamo non è riuscito: resta il primo risultato
        stats = {**(first.stats or {}), **(again.stats or {})}
        for key in ("tokens_in", "tokens_out", "cost_usd", "duration_ms"):
            values = [float(r.stats[key]) for r in (first, again) if r.stats and r.stats.get(key)]
            if values:
                stats[key] = sum(values) if key == "cost_usd" else int(sum(values))
        return replace(again, stats=stats, tools=[*first.tools, *again.tools],
                       proposals=[*first.proposals, *again.proposals])  # fmt: skip

    async def keep_going(
        first: AgentResult, limits: Limits, forward: Callable[[ServerSentEvent], Awaitable[None]]
    ) -> AgentResult:
        """Dopo «Continua» sul budget del giro: stessa conversazione, dal modello raggiunto."""
        async with sessionmaker() as session:
            session.add(Message(
                conversation_id=conversation_id, role="user", content=CONTINUE_PROMPT,
                request_id=prepared.request_id,
            ))  # fmt: skip
            await session.commit()
            rows = list(await session.scalars(
                select(Message).where(Message.conversation_id == conversation_id)
                .order_by(Message.created_at)
            ))  # fmt: skip
        ladder = from_rung(prepared.ladder, first.model, bool((first.stats or {}).get("think")))
        again = await run_agent(
            provider, sessionmaker,
            replace(prepared, history=[to_chat_message(m) for m in rows], ladder=ladder,
                    auto_start=rung_key(ladder[0]) if prepared.auto else None),
            limits, forward,
        )  # fmt: skip
        return replace(again, tools=[*first.tools, *again.tools],
                       proposals=[*first.proposals, *again.proposals],
                       escalations=[*first.escalations, *again.escalations])  # fmt: skip

    async def work() -> TeamTask:
        async with sessionmaker() as session:
            row = await session.get(TeamTask, task_id)
            assert row is not None
            row.status = "running"
            await session.commit()
        await emit(_event("task_start", task_id=str(task_id), agent=task.agent.name,
                          remote=remote))  # fmt: skip

        async def forward(event: ServerSentEvent) -> None:
            data = event.data if isinstance(event.data, dict) else {}
            await emit(_event("task_event", task_id=str(task_id), event=event.event, data=data))

        limits = Limits.from_settings(
            max_steps=min(max_steps, REVIEW_MAX_STEPS) if run.review else max_steps, num_ctx=num_ctx
        )
        if not run.review:
            from app.config import get_settings

            limits = replace(limits, read_tokens=get_settings().team_task_read_tokens)
        result = None
        if can_edit and not run.review and workspace is not None and prepared.auto:
            # Scrittura ibrida (se accesa): il modello capace pianifica, quello locale scrive.
            async with sessionmaker() as session:
                roles = await hybrid.roles_for(
                    session, models, workspace, preferred_writer=task.agent.auto_start,
                    cloud_allowed=run.consent, normalize=normalize,
                )  # fmt: skip
            if roles is not None:
                wanted = (
                    task.instruction
                    if run.request in task.instruction
                    else f"Richiesta: {run.request}\n\nIl tuo compito: {task.instruction}"
                )
                result = await hybrid.write(
                    provider, sessionmaker, prepared, roles, wanted, forward, num_ctx
                )
        if result is None:
            result = await run_agent(provider, sessionmaker, prepared, limits, forward)
        # Budget del giro esaurito (token o tempo): l'utente può farlo continuare, nella stessa
        # conversazione e con il doppio del budget, invece di perdere il lavoro fatto.
        while (
            result.status == "error"
            and result.error
            and EXECUTION_BUDGET in result.error
            and run.ask_budget is not None
            and await run.ask_budget(
                f"execution:{task_id}",
                {
                    "level": "Execution",
                    "reason": result.error,
                    "task_id": str(task_id),
                    "agent": task.agent.name,
                    "new_limit": doubled(limits),
                },
            )  # fmt: skip
        ):
            limits = replace(limits, max_tokens=limits.max_tokens * 2,
                             max_minutes=limits.max_minutes * 2)  # fmt: skip
            result = await keep_going(result, limits, forward)
        if (
            result.ok
            and can_edit
            and not run.review
            and not result.proposals
            and claims_files(result.text)
        ):
            result = await nudge(result, limits, forward)
            # Ancora niente da approvare: sale di gradino (visto dal vivo: qwen3 raccontava le
            # modifiche, la correzione partiva da Claude e la scrittura restava tutta a lui).
            for _ in range(NO_EDIT_STEP_UPS):
                if not (result.ok and not result.proposals and claims_files(result.text)):
                    break
                stepped = await nudge(result, limits, forward, step_up=True)
                if stepped is result:
                    break
                result = stepped
        # Revisione senza esito: richiamo, poi un altro gradino.
        if result.ok and run.review and review_verdict(result.text or "") is None:
            result = await nudge(result, limits, forward, NO_VERDICT_NUDGE)
            if result.ok and review_verdict(result.text or "") is None:
                result = await nudge(result, limits, forward, NO_VERDICT_NUDGE, step_up=True)
        # Verifiche dichiarate («testato», «verificato») senza nessun comando eseguito: se può
        # eseguirne, le esegua davvero; altrimenti la consegna lo dirà (vedi finish).
        if (
            result.ok and not run.review and "run_command" in offered
            and claimed_checks(result.text)
            and not any(t.get("name") == "run_command" for t in result.tools)
        ):  # fmt: skip
            result = await nudge(result, limits, forward, CHECKS_NUDGE)
        error = result.error
        if result.escalation is not None:
            data = result.escalation
            error = (f"Serve il modello remoto {data.get('to_label')} ({data.get('reason')}), "
                     "ma il cloud non è stato permesso per questa esecuzione.")  # fmt: skip
        return await finish(result.status, result.text or (error or ""), result.model,
                            result.stats, error, result.escalations)  # fmt: skip

    lock = lock_for(ladder[0])
    if lock is None:
        return await work()  # i modelli cloud non occupano la GPU: in parallelo
    queued = utcnow()
    async with lock:
        if run.note_wait is not None:
            await run.note_wait("gpu", task.agent.name, queued)
        return await work()
