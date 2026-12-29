"""Versione installata e versione più nuova pubblicata."""

from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel
from sqlalchemy import func, select

from app.api.deps import SessionDep
from app.config import get_settings
from app.db.models import TeamRun
from app.services import updates

router = APIRouter(prefix="/updates", tags=["updates"])


class UpdatesIn(BaseModel):
    check: bool


async def _out(session: SessionDep, force: bool = False) -> dict[str, Any]:
    check = await updates.enabled(session)
    # Spento: niente parte verso GitHub, se non premendo «Controlla adesso».
    found = await updates.latest(force) if check or force else updates.Latest()
    current = updates.current_version()
    busy = await session.scalar(
        select(func.count()).select_from(TeamRun).where(TeamRun.status.in_(("running", "pending")))
    )
    return {
        "version": current,
        "kind": get_settings().install_kind,
        "check": check,
        "latest": found.version,
        "available": updates.newer(found.version, current),
        "notes": found.notes,
        "url": found.url,
        "error": found.error,
        # Lavori al tavolo in corso: l'aggiornamento riavvia l'app e li interromperebbe.
        "busy": busy or 0,
    }


@router.get("")
async def get_updates(session: SessionDep) -> dict[str, Any]:
    return await _out(session)


@router.post("/check")
async def check_now(session: SessionDep) -> dict[str, Any]:
    return await _out(session, force=True)


@router.put("")
async def put_updates(session: SessionDep, body: UpdatesIn) -> dict[str, Any]:
    await updates.set_enabled(session, body.check)
    return await _out(session)
