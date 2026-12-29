"""Impostazioni, generazione e calendario del briefing.

Impostazioni in `app_settings["assistant"]`: spento di default. Acceso, la coda dei lavori
genera il briefing ogni giorno all'ora scelta (lavoro `assistant_briefing`); spegnendolo il
lavoro in coda si toglie. L'ultimo briefing resta in `app_settings["assistant_briefing"]` (lo
mostra l'Attività) e, se richiesto, arriva anche nella chat «Assistente · briefing».
"""

import re
import uuid
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.assistant.briefing import build, to_markdown
from app.db.models import AppSetting, Conversation, Job, Message, utcnow

SETTINGS_KEY = "assistant"
BRIEFING_KEY = "assistant_briefing"
JOB = "assistant_briefing"
DEFAULTS: dict[str, Any] = {"enabled": False, "at_time": "08:30", "post_to_chat": True,
                            "conversation_id": None}  # fmt: skip


async def load_settings(session: AsyncSession) -> dict[str, Any]:
    row = await session.get(AppSetting, SETTINGS_KEY)
    return {**DEFAULTS, **(row.value if row and isinstance(row.value, dict) else {})}


async def save_settings(session: AsyncSession, changes: dict[str, Any]) -> dict[str, Any]:
    current = await load_settings(session)
    if "at_time" in changes and not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", changes["at_time"]):
        raise ValueError("Orario nel formato HH:MM")
    merged = {**current, **{k: v for k, v in changes.items() if k in DEFAULTS}}
    row = await session.get(AppSetting, SETTINGS_KEY)
    if row is None:
        session.add(AppSetting(key=SETTINGS_KEY, value=merged))
    else:
        row.value = merged
    await session.commit()
    return merged


async def last_briefing(session: AsyncSession) -> dict[str, Any] | None:
    row = await session.get(AppSetting, BRIEFING_KEY)
    return row.value if row and isinstance(row.value, dict) else None


def next_delay(at_time: str, now: datetime | None = None) -> float:
    """Secondi fino al prossimo «at_time» in ora locale."""
    local = (now or utcnow()).astimezone()
    hour, minute = (int(x) for x in at_time.split(":"))
    target = local.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if target <= local:
        target += timedelta(days=1)
    return (target - local).total_seconds()


async def schedule(sessionmaker: async_sessionmaker[AsyncSession], jobs: Any) -> None:
    """Allinea la coda alle impostazioni: un lavoro all'ora giusta se acceso, nessuno se spento."""
    async with sessionmaker() as session:
        settings = await load_settings(session)
        if not settings["enabled"]:
            await session.execute(delete(Job).where(Job.kind == JOB, Job.status == "queued"))
            await session.commit()
            return
    if jobs is not None:
        await jobs.enqueue(JOB, {}, key="daily", delay_s=next_delay(settings["at_time"]),
                           max_attempts=2)  # fmt: skip


async def generate(sessionmaker: async_sessionmaker[AsyncSession]) -> dict[str, Any]:
    """Prepara il briefing, lo salva e (se richiesto) lo scrive nella chat dell'assistente."""
    async with sessionmaker() as session:
        data = (await build(session)).as_dict()
        row = await session.get(AppSetting, BRIEFING_KEY)
        if row is None:
            session.add(AppSetting(key=BRIEFING_KEY, value=data))
        else:
            row.value = data
        settings = await load_settings(session)
        if settings["post_to_chat"]:
            conversation = None
            if settings["conversation_id"]:
                conversation = await session.get(
                    Conversation, uuid.UUID(settings["conversation_id"])
                )
            if conversation is None:
                conversation = Conversation(title="Assistente · briefing", model="assistente")
                session.add(conversation)
                await session.flush()
            session.add(Message(conversation_id=conversation.id, role="assistant",
                                model="assistente", content=to_markdown(data)))  # fmt: skip
            conversation.updated_at = utcnow()
            data["conversation_id"] = str(conversation.id)
            stored = await session.get(AppSetting, SETTINGS_KEY)
            value = {**settings, "conversation_id": str(conversation.id)}
            if stored is None:
                session.add(AppSetting(key=SETTINGS_KEY, value=value))
            else:
                stored.value = value
        await session.commit()
    return data


async def run_job(sessionmaker: async_sessionmaker[AsyncSession], jobs: Any) -> None:
    """Il lavoro della coda: genera solo se l'assistente è acceso, poi si rimette in calendario."""
    async with sessionmaker() as session:
        enabled = (await load_settings(session))["enabled"]
    if not enabled:
        return
    try:
        await generate(sessionmaker)
    finally:
        await schedule(sessionmaker, jobs)
