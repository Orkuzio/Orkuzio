"""Traccia di una richiesta: modelli, strumenti, agenti e lavori in una timeline."""

from typing import Any

from fastapi import APIRouter, HTTPException, status

from app.api.deps import SessionDep
from app.services import trace

router = APIRouter(prefix="/trace", tags=["trace"])


@router.get("")
async def recent(session: SessionDep, limit: int = 30) -> list[dict[str, Any]]:
    return await trace.recent_traces(session, min(max(limit, 1), 200))


@router.get("/{request_id}")
async def get_trace(session: SessionDep, request_id: str) -> dict[str, Any]:
    result = await trace.build_trace(session, request_id[:64])
    if result is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Nessuna traccia per questa richiesta")
    return result
