"""Coda dei lavori e reset dei dati."""

import asyncio
from typing import Literal

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from app.api.deps import IndexerDep, SessionDep, SessionmakerDep
from app.db.models import Conversation, Fact, IndexedFile, Task, Team
from app.services import reset as reset_service
from app.services.jobs import get_jobs
from app.system import gpu

router = APIRouter(tags=["admin"])


def _jobs():  # noqa: ANN202
    jobs = get_jobs()
    if jobs is None:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Coda dei lavori non attiva")
    return jobs


@router.get("/jobs")
async def jobs_summary() -> dict[str, object]:
    jobs = get_jobs()
    if jobs is None:
        return {"counts": {}, "paused": False, "gpu": gpu.activity.snapshot(), "jobs": []}
    return await jobs.summary()


@router.post("/jobs/retry")
async def retry_jobs() -> dict[str, int]:
    return {"queued": await _jobs().retry_failed()}


class PauseIn(BaseModel):
    paused: bool


@router.post("/jobs/pause")
async def pause_jobs(body: PauseIn) -> dict[str, bool]:
    jobs = _jobs()
    jobs.paused = body.paused
    if body.paused:
        jobs.preempt()
    return {"paused": jobs.paused}


@router.get("/admin/reset")
async def reset_preview(session: SessionDep) -> dict[str, int]:
    """Quanto c'è in ogni ambito, per la schermata del reset."""

    async def count(model: type, *where: object) -> int:
        return int(await session.scalar(select(func.count()).select_from(model).where(*where)) or 0)  # type: ignore[arg-type]

    return {
        "conversations": await count(Conversation, Conversation.kind == "chat"),
        "memory": await count(Fact, Fact.status == "active"),
        "index": await count(IndexedFile),
        "tasks": await count(Task),
        "teams": await count(Team),
    }


class ResetIn(BaseModel):
    scopes: list[reset_service.Scope] = Field(min_length=1)
    # Va scritto a mano nella schermata: niente reset per un clic sbagliato.
    confirm: Literal["RESET"]
    backup: bool = True


class ResetOut(BaseModel):
    counts: dict[str, int]
    backup: str | None = None


@router.post("/admin/reset")
async def reset_data(body: ResetIn, sessionmaker: SessionmakerDep, indexer: IndexerDep) -> ResetOut:
    backup = None
    if body.backup:
        try:
            backup = await asyncio.to_thread(reset_service.run_backup)
        except reset_service.ResetError as exc:
            raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(exc)) from exc
    counts = await reset_service.reset(
        sessionmaker, indexer.qdrant, list(dict.fromkeys(body.scopes))
    )
    from app.security import audit

    await audit.record(
        sessionmaker,
        kind="admin",
        name="reset dei dati",
        actor="utente",
        outcome="done",
        args={"ambiti": body.scopes, "backup": body.backup},
        detail=str(counts),
    )
    return ResetOut(counts=counts, backup=backup)


# --- arresto di emergenza e registro delle azioni ---------------------------------------------


class StopIn(BaseModel):
    active: bool
    reason: str = Field(default="", max_length=300)


@router.get("/admin/emergency-stop")
async def emergency_status(session: SessionDep) -> dict[str, object]:
    """`working`: c'è qualcosa da fermare (la barra laterale mostra il pulsante solo allora)."""
    from app.security import policy
    from app.system import gpu

    return {**await policy.load_stop(session), "working": gpu.activity.working()}


@router.post("/admin/emergency-stop")
async def emergency_stop(session: SessionDep, body: StopIn) -> dict[str, object]:
    """Ferma tutto: strumenti di chat, tavolo e routine, coda dei lavori. Resta anche dopo un
    riavvio, finché non si riprende."""
    from app.security import audit, policy

    state = await policy.set_stop(session, body.active, body.reason)
    jobs = get_jobs()
    if jobs is not None:
        jobs.paused = body.active
        if body.active:
            jobs.preempt()
    if body.active:
        from app.services.team.manager import get_manager

        team_runs = get_manager()
        if team_runs is not None:
            await team_runs.stop_all()  # i lavori del tavolo si fermano e si chiudono
    await audit.record(
        None,
        session=session,
        kind="admin",
        name="arresto di emergenza",
        actor="utente",
        outcome="done",
        detail=("attivato" if body.active else "ripreso")
        + (f": {body.reason}" if body.reason else ""),
    )
    await session.commit()
    return state


@router.get("/audit")
async def audit_log(
    session: SessionDep,
    limit: int = 200,
    kind: str | None = None,
    outcome: str | None = None,
    request_id: str | None = None,
) -> list[dict[str, object]]:
    from app.security import audit

    rows = await audit.recent(
        session, limit=limit, kind=kind, outcome=outcome, request_id=request_id
    )
    return [
        {
            "id": str(r.id),
            "at": r.at.isoformat(),
            "request_id": r.request_id,
            "actor": r.actor,
            "conversation_id": str(r.conversation_id) if r.conversation_id else None,
            "kind": r.kind,
            "name": r.name,
            "args": r.args,
            "outcome": r.outcome,
            "detail": r.detail,
            "specialist": r.specialist,
            "skills": r.skills,
        }
        for r in rows
    ]
