"""Routine (piano, evoluzione 8): agenti che lavorano da soli a intervalli.

Ogni routine ha un'istruzione e una frequenza. All'ora giusta la coda dei lavori la esegue come
una chat vera (stessi modelli, strumenti e privacy del workspace), in una conversazione dedicata
«Routine · nome»: lì arriva il rapporto, un messaggio per esecuzione. Passando dalla coda, una
routine cede la GPU alla chat (si interrompe e riprova dopo) e ritenta dopo un errore.

Senza nessuno davanti, gli strumenti che chiedono conferma (comandi fuori dalla sandbox, azioni
sui servizi collegati) non partono: la routine lo scrive nel rapporto.
"""

import asyncio
import dataclasses
import logging
import uuid
from datetime import datetime, timedelta
from typing import Any

from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.schemas import ChatRequest
from app.db.models import Conversation, Routine, utcnow

log = logging.getLogger(__name__)

# Modelli pronti, proposti nell'interfaccia.
TEMPLATES: list[dict[str, Any]] = [
    {
        "name": "Attività git di oggi",
        "schedule": "weekdays", "at_time": "18:30", "needs_workspace": True,
        "prompt": "Riassumi l'attività git di oggi in questo workspace: usa git_log e git_show "
                  "per i commit delle ultime 24 ore, raggruppa per tema, segnala cosa è rimasto "
                  "a metà o senza test. Breve, in elenco.",
    },
    {
        "name": "Attività aperte",
        "schedule": "weekdays", "at_time": "09:00", "needs_workspace": True,
        "prompt": "Controlla le attività aperte (list_tasks): quali sono ferme da più tempo, "
                  "quali sembrano già fatte guardando il codice e i commit recenti, e proponi "
                  "le tre da fare oggi, in ordine.",
    },
    {
        "name": "Test rotti",
        "schedule": "daily", "at_time": "02:00", "needs_workspace": True,
        "prompt": "Lancia i test del progetto con run_command (nella sandbox) e riporta l'esito: "
                  "se qualcosa fallisce, indica il test, l'errore e il file probabile della "
                  "causa. Non modificare file.",
    },
]  # fmt: skip

ROUTINE_NOTE = (
    "\n\n(Questa è una routine automatica: nessuno è davanti allo schermo. Non usare strumenti "
    "che chiedono conferma all'utente; se ne servirebbe uno, dillo nel rapporto. Rispondi con un "
    "rapporto chiaro e breve.)"
)


# Routine avviate da un evento nel repository git del workspace (services/routine_triggers.py).
EVENT_TRIGGERS = ("commit", "changes")


def _local_now() -> datetime:
    return datetime.now().astimezone()


def next_run(routine: Routine, after: datetime | None = None) -> datetime | None:
    """Prossima esecuzione dopo `after` (ora locale per daily e weekdays)."""
    if not routine.enabled or routine.schedule in EVENT_TRIGGERS:
        return None  # parte da un evento, non a un orario
    now = (after or _local_now()).astimezone()
    if routine.schedule == "hourly":
        return now + timedelta(hours=max(1, min(routine.every_hours, 168)))
    hour, minute = (int(x) for x in (routine.at_time or "18:00").split(":"))
    candidate = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if candidate <= now:
        candidate += timedelta(days=1)
    while routine.schedule == "weekdays" and candidate.weekday() >= 5:
        candidate += timedelta(days=1)
    return candidate


def schedule(jobs: Any, routine: Routine) -> None:
    """Mette in coda la prossima esecuzione (sostituisce quella già in coda)."""
    if jobs is None or routine.next_run_at is None:
        return
    when = routine.next_run_at
    if when.tzinfo is None:
        when = when.astimezone()
    delay = max(0.0, (when - _local_now()).total_seconds())
    jobs.schedule("routine_run", {"routine_id": str(routine.id)}, key=str(routine.id),
                  delay_s=delay, max_attempts=3)  # fmt: skip


async def run(
    routine_id: uuid.UUID,
    sessionmaker: async_sessionmaker[AsyncSession],
    provider: Any,
    *,
    default_model: str,
    num_ctx: int,
    max_steps: int,
    reschedule: bool = True,
    reason: str = "",
) -> str:
    """Esegue la routine adesso. Restituisce il testo del rapporto (o solleva l'errore)."""
    from app.runtime.run import Limits, run_agent
    from app.security import policy
    from app.services.chat import prepare_chat
    from app.services.jobs import current_job, get_jobs

    async with sessionmaker() as session:
        routine = await session.get(Routine, routine_id)
        if routine is None:
            return ""
        if policy.stop_active():
            raise RuntimeError("Arresto di emergenza attivo: routine non eseguita")
        routine.last_status = "running"
        await session.commit()
        conversation_id = routine.conversation_id
        if conversation_id is not None and await session.get(Conversation, conversation_id) is None:
            conversation_id = None  # chat dei rapporti eliminata: se ne apre una nuova
        stamp = _local_now().strftime("%d/%m/%Y %H:%M")
        body = ChatRequest(
            conversation_id=conversation_id,
            workspace_id=routine.workspace_id if conversation_id is None else None,
            model=routine.model or "auto",
            content=f"[Routine «{routine.name}» · {stamp}"
            + (f" · avviata da: {reason}" if reason else "")
            + f"]\n{routine.prompt}{ROUTINE_NOTE}",
        )
        name = routine.name
        team_id = routine.team_id

    error = ""
    report = ""
    created: uuid.UUID | None = None
    cancelled = False
    try:
        if team_id is not None:
            report, error, created = await _run_with_team(
                sessionmaker, provider, routine_id, team_id, name, body.content,
                conversation_id, num_ctx=num_ctx, max_steps=max_steps,
            )  # fmt: skip
        else:
            async with sessionmaker() as session:
                prepared = await prepare_chat(session, body, default_model, provider)
                # Stesso lavoro della coda (ripreso dopo un errore, un riavvio o la chat che si è
                # presa la GPU): le azioni esterne già fatte non si ripetono.
                job = current_job.get()
                prepared = dataclasses.replace(
                    prepared,
                    actor=f"routine {name}",
                    idempotency_scope=f"routine:{routine_id}:{job}" if job else "",
                )
                created = prepared.conversation_id
                if conversation_id is None:
                    conversation = await session.get(Conversation, prepared.conversation_id)
                    if conversation is not None:
                        conversation.title = f"Routine · {name}"
                        await session.commit()
            result = await run_agent(
                provider,
                sessionmaker,
                prepared,
                Limits.from_settings(max_steps=max_steps, num_ctx=num_ctx),
            )
            # Il rapporto è la risposta finale, dopo gli strumenti.
            report = result.text
            error = result.error or ""
    except asyncio.CancelledError:
        cancelled = True  # la chat ha ripreso la GPU: la coda la riesegue tra poco
        raise
    except HTTPException as exc:
        error = str(exc.detail)
    except Exception as exc:
        error = f"{type(exc).__name__}: {exc}"
        raise
    finally:
        async with sessionmaker() as session:
            routine = await session.get(Routine, routine_id)
            if routine is not None:
                if conversation_id is None and created is not None:
                    routine.conversation_id = created
                if cancelled:
                    # Interrotta dalla chat: la coda la riprende, l'orario non cambia.
                    routine.last_status = "waiting"
                    await session.commit()
                else:
                    routine.last_run_at = utcnow()
                    routine.last_status = "error" if error else "ok"
                    routine.last_error = error[:2000]
                    if reschedule:
                        routine.next_run_at = next_run(routine)
                    await session.commit()
                    if reschedule:
                        schedule(get_jobs(), routine)
    if error:
        raise RuntimeError(error)
    return report


async def _run_with_team(
    sessionmaker: async_sessionmaker[AsyncSession],
    provider: Any,
    routine_id: uuid.UUID,
    team_id: uuid.UUID,
    name: str,
    request: str,
    conversation_id: uuid.UUID | None,
    *,
    num_ctx: int,
    max_steps: int,
) -> tuple[str, str, uuid.UUID | None]:
    """La routine come lavoro del tavolo: piano, agenti in parallelo, revisione, sintesi.

    Nessuno davanti allo schermo: il cloud resta spento (salvo il budget del giorno) e ciò che va
    confermato non parte. Se la coda la riprende (errore, riavvio, la chat che si prende la GPU),
    riprende lo stesso lavoro dai compiti non finiti. La sintesi è il rapporto, nella chat della
    routine con il link al lavoro. Restituisce (rapporto, errore, chat dei rapporti)."""
    from sqlalchemy import select

    from app.db.models import Message, Team, TeamRun, TeamTask
    from app.services.jobs import current_job
    from app.services.team.runner import create_run, execute_run

    job = current_job.get()
    async with sessionmaker() as session:
        team = await session.get(Team, team_id)
        if team is None:
            return "", "Il tavolo della routine non esiste più", None
        existing = None
        if job is not None:
            # Stesso lavoro della coda: interrotto (running) o finito male (error, stopped) in un
            # tentativo precedente. Si riprende quello, non se ne apre uno nuovo: stesse ricevute,
            # le azioni esterne già fatte non si ripetono.
            candidates = await session.scalars(
                select(TeamRun).where(
                    TeamRun.team_id == team_id,
                    TeamRun.status.in_(("running", "error", "stopped")),
                )
            )
            existing = next(
                (r for r in candidates if (r.state or {}).get("routine_job") == str(job)), None
            )
            if existing is not None and existing.status != "running":
                for task in await session.scalars(
                    select(TeamTask).where(
                        TeamTask.run_id == existing.id, TeamTask.status == "error"
                    )
                ):
                    task.status = "pending"
                existing.status, existing.error = "running", None
                existing.state = {k: v for k, v in (existing.state or {}).items() if k != "budget"}
                await session.commit()
        workspace_id = team.workspace_id
    resume = existing is not None
    run_id = (
        existing.id if existing is not None else await create_run(sessionmaker, team_id, request)
    )
    if run_id is None:
        return "", "Il tavolo della routine non esiste più", None
    if not resume:
        async with sessionmaker() as session:
            row = await session.get(TeamRun, run_id)
            assert row is not None
            row.state = {"routine": str(routine_id), "routine_name": name,
                         "routine_job": str(job) if job else None, "unattended": True}  # fmt: skip
            await session.commit()

    error = ""
    # Interrotto (la chat riprende la GPU, spegnimento): il lavoro resta «running» e lo riprende la
    # coda alla prossima esecuzione di questa routine.
    async for event in execute_run(
        provider, sessionmaker, run_id, resume=resume, num_ctx=num_ctx, max_steps=max_steps,
        shutting_down=lambda: True,
    ):  # fmt: skip
        if event.event == "error" and isinstance(event.data, dict):
            error = str(event.data.get("message") or "errore")
    async with sessionmaker() as session:
        run = await session.get(TeamRun, run_id)
        assert run is not None
        if run.status != "done" and not error:
            error = run.error or f"lavoro del tavolo {run.status}"
        report = run.summary.strip()
        conversation = await session.get(Conversation, conversation_id) if conversation_id else None
        if conversation is None:
            conversation = Conversation(title=f"Routine · {name}", model="tavolo",
                                        workspace_id=workspace_id)  # fmt: skip
            session.add(conversation)
            await session.flush()
        request_id = run_id.hex[:16]
        session.add(Message(conversation_id=conversation.id, role="user", content=request,
                            request_id=request_id))  # fmt: skip
        session.add(Message(
            conversation_id=conversation.id, role="assistant",
            content=(report or f"Il lavoro del tavolo non ha prodotto una sintesi ({error}).")
            + f"\n\n[Apri il lavoro del tavolo](/team?team={team_id}&run={run_id})",
            model="tavolo", request_id=request_id,
        ))  # fmt: skip
        await session.commit()
        return report, error, conversation.id
