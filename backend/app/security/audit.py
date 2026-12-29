"""Registro unico delle azioni: strumenti, approvazioni, amministrazione.

Ogni evento ha chi l'ha fatto (utente, chat, agente, routine), cosa, con quali argomenti (i
campi con nomi da segreto sono oscurati, i valori lunghi tagliati), l'esito e il `request_id`
che lega le azioni di una stessa richiesta. Scrivere nel registro non deve mai far fallire
l'azione: un errore qui finisce nel log e basta.
"""

import logging
import re
import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.models import AuditEvent

log = logging.getLogger(__name__)

SECRET_KEYS = re.compile(r"(pass(word)?|secret|token|api[_-]?key|authorization|cookie|key)$", re.I)
MAX_VALUE_CHARS = 400


def redact(value: Any, depth: int = 0) -> Any:
    """Argomenti salvabili: niente segreti, niente testi enormi."""
    if depth > 4:
        return "…"
    if isinstance(value, dict):
        return {
            str(k): ("[oscurato]" if SECRET_KEYS.search(str(k)) else redact(v, depth + 1))
            for k, v in list(value.items())[:40]
        }
    if isinstance(value, list):
        return [redact(v, depth + 1) for v in value[:20]]
    if isinstance(value, str) and len(value) > MAX_VALUE_CHARS:
        return value[:MAX_VALUE_CHARS] + f"… ({len(value)} caratteri)"
    return value


async def record(
    sessionmaker: async_sessionmaker[AsyncSession] | None,
    *,
    kind: str,
    name: str,
    outcome: str,
    actor: str = "",
    request_id: str = "",
    conversation_id: uuid.UUID | None = None,
    args: dict[str, Any] | None = None,
    detail: str = "",
    session: AsyncSession | None = None,
    specialist: str = "",
    skills: list[str] | None = None,
) -> None:
    event = AuditEvent(
        kind=kind,
        name=name[:120],
        outcome=outcome,
        actor=actor[:120],
        request_id=request_id[:64],
        conversation_id=conversation_id,
        args=redact(args or {}),
        detail=detail[:2000],
        specialist=specialist[:60],
        skills=list(skills or [])[:20],
    )
    try:
        if session is not None:
            session.add(event)
            await session.flush()
            return
        if sessionmaker is None:
            # Mai una sessione «predefinita»: nei test finirebbe nel database vero.
            raise ValueError("audit.record vuole session o sessionmaker")
        async with sessionmaker() as own:
            own.add(event)
            await own.commit()
    except Exception:  # noqa: BLE001
        log.warning("Evento non registrato: %s %s", kind, name, exc_info=True)


async def recent(
    session: AsyncSession,
    *,
    limit: int = 200,
    kind: str | None = None,
    outcome: str | None = None,
    request_id: str | None = None,
    conversation_id: uuid.UUID | None = None,
) -> list[AuditEvent]:
    query = select(AuditEvent).order_by(AuditEvent.at.desc()).limit(min(limit, 1000))
    if kind:
        query = query.where(AuditEvent.kind == kind)
    if outcome:
        query = query.where(AuditEvent.outcome == outcome)
    if request_id:
        query = query.where(AuditEvent.request_id == request_id)
    if conversation_id:
        query = query.where(AuditEvent.conversation_id == conversation_id)
    return list(await session.scalars(query))
