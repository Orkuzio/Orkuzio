"""Routine: agenti che lavorano da soli a intervalli."""

import re
import uuid
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, HTTPException, Response, status
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import delete, select

from app.api.deps import SessionDep
from app.db.models import Job, Routine, Team, Workspace
from app.services import routines
from app.services.jobs import get_jobs

router = APIRouter(prefix="/routines", tags=["routines"])


class RoutineIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    prompt: str = Field(min_length=10, max_length=8000)
    schedule: Literal["daily", "weekdays", "hourly", "commit", "changes"] = "daily"
    at_time: str = "18:00"
    every_hours: int = Field(default=6, ge=1, le=168)
    workspace_id: uuid.UUID | None = None
    model: str = Field(default="auto", min_length=1, max_length=200)
    # Eseguita dal tavolo: il workspace è quello del tavolo.
    team_id: uuid.UUID | None = None
    enabled: bool = True

    @field_validator("at_time")
    @classmethod
    def _time(cls, value: str) -> str:
        if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", value):
            raise ValueError("Orario nel formato HH:MM")
        return value


class RoutineOut(BaseModel):
    id: uuid.UUID
    name: str
    prompt: str
    schedule: str
    at_time: str
    every_hours: int
    workspace_id: uuid.UUID | None
    model: str
    team_id: uuid.UUID | None = None
    enabled: bool
    conversation_id: uuid.UUID | None
    last_run_at: datetime | None
    next_run_at: datetime | None
    last_status: str
    last_error: str


def _out(r: Routine) -> RoutineOut:
    return RoutineOut.model_validate(r, from_attributes=True)


async def _get(session: SessionDep, routine_id: uuid.UUID) -> Routine:
    routine = await session.get(Routine, routine_id)
    if routine is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Routine non trovata")
    return routine


@router.get("/templates")
async def templates() -> list[dict[str, object]]:
    return routines.TEMPLATES


@router.get("", response_model=list[RoutineOut])
async def list_routines(session: SessionDep) -> list[RoutineOut]:
    rows = await session.scalars(select(Routine).order_by(Routine.created_at))
    return [_out(r) for r in rows]


async def _save(session: SessionDep, routine: Routine, body: RoutineIn) -> RoutineOut:
    if body.team_id is not None:
        team = await session.get(Team, body.team_id)
        if team is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Tavolo non trovato")
        if body.workspace_id and team.workspace_id and body.workspace_id != team.workspace_id:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_CONTENT,
                "Il tavolo lavora su un altro workspace: scegli il suo o nessuno",
            )
        body = body.model_copy(update={"workspace_id": team.workspace_id})
    if body.workspace_id and await session.get(Workspace, body.workspace_id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Workspace non trovato")
    if body.schedule in routines.EVENT_TRIGGERS and body.workspace_id is None:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            "Per partire da un commit o da file cambiati serve un workspace",
        )
    if body.schedule != routine.schedule or body.workspace_id != routine.workspace_id:
        routine.trigger_state = None  # si riparte dallo stato attuale, senza avvii arretrati
    for key, value in body.model_dump().items():
        setattr(routine, key, value)
    routine.next_run_at = routines.next_run(routine)
    await session.commit()
    await session.refresh(routine)
    routines.schedule(get_jobs(), routine)
    return _out(routine)


@router.post("", response_model=RoutineOut, status_code=status.HTTP_201_CREATED)
async def create_routine(session: SessionDep, body: RoutineIn) -> RoutineOut:
    routine = Routine(name=body.name, prompt=body.prompt)
    session.add(routine)
    return await _save(session, routine, body)


@router.put("/{routine_id}", response_model=RoutineOut)
async def update_routine(session: SessionDep, routine_id: uuid.UUID, body: RoutineIn) -> RoutineOut:
    return await _save(session, await _get(session, routine_id), body)


@router.delete("/{routine_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_routine(session: SessionDep, routine_id: uuid.UUID) -> Response:
    await session.delete(await _get(session, routine_id))
    # Via anche l'esecuzione già in coda.
    await session.execute(
        delete(Job).where(
            Job.kind == "routine_run", Job.key == str(routine_id), Job.status == "queued"
        )
    )
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/{routine_id}/run", response_model=RoutineOut)
async def run_now(session: SessionDep, routine_id: uuid.UUID) -> RoutineOut:
    """In coda adesso: parte appena la chat lascia libera la GPU."""
    routine = await _get(session, routine_id)
    jobs = get_jobs()
    if jobs is None:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Coda dei lavori non attiva")
    await jobs.enqueue("routine_run", {"routine_id": str(routine.id)}, key=str(routine.id),
                       max_attempts=3)  # fmt: skip
    routine.last_status = "queued"
    await session.commit()
    return _out(routine)
