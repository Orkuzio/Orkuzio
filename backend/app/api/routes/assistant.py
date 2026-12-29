"""Assistente proattivo: impostazioni (spento di default), briefing, ripresa su conferma."""

import uuid
from typing import Any

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel, Field

from app.api.deps import SessionDep, SessionmakerDep
from app.assistant import service
from app.db.models import TeamRun
from app.services.jobs import get_jobs

router = APIRouter(prefix="/assistant", tags=["assistant"])


class AssistantSettingsIn(BaseModel):
    enabled: bool | None = None
    at_time: str | None = Field(default=None, pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    post_to_chat: bool | None = None


@router.get("/settings")
async def get_settings(session: SessionDep) -> dict[str, Any]:
    return await service.load_settings(session)


@router.put("/settings")
async def put_settings(
    body: AssistantSettingsIn, session: SessionDep, sessionmaker: SessionmakerDep
) -> dict[str, Any]:
    saved = await service.save_settings(session, body.model_dump(exclude_none=True))
    await service.schedule(sessionmaker, get_jobs())
    return saved


@router.get("/briefing")
async def briefing(session: SessionDep) -> dict[str, Any]:
    return {"settings": await service.load_settings(session),
            "briefing": await service.last_briefing(session)}  # fmt: skip


@router.post("/briefing")
async def generate(sessionmaker: SessionmakerDep) -> dict[str, Any]:
    """Il briefing adesso (su richiesta funziona anche ad assistente spento)."""
    return await service.generate(sessionmaker)


@router.post("/dismiss/{run_id}", status_code=status.HTTP_204_NO_CONTENT)
async def dismiss(run_id: uuid.UUID, session: SessionDep) -> None:
    """Un lavoro incompleto che non interessa più: non compare nei prossimi briefing."""
    run = await session.get(TeamRun, run_id)
    if run is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Lavoro non trovato")
    run.state = {**(run.state or {}), "dismissed": True}
    await session.commit()
