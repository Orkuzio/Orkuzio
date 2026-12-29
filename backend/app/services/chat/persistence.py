"""Salvataggio dei messaggi e statistiche della risposta."""

import logging
import uuid
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agents.auto import (
    Rung,
)
from app.db.models import (
    Conversation,
    Message,
    utcnow,
)
from app.llm.base import (
    ModelProvider,
    ToolCall,
    Usage,
)
from app.services.chat.prepare import PreparedChat

log = logging.getLogger(__name__)


# --- persistenza ---------------------------------------------------------------------------


async def _save_message(
    sessionmaker: async_sessionmaker[AsyncSession], message: Message
) -> uuid.UUID:
    async with sessionmaker() as session:
        session.add(message)
        conversation = await session.get(Conversation, message.conversation_id)
        if conversation is not None:
            conversation.updated_at = utcnow()
        await session.commit()
        return message.id


def _call_row(call: ToolCall) -> dict[str, Any]:
    """Una chiamata salvata: con i dati del servizio da rimandare (es. firma di Gemini)."""
    row: dict[str, Any] = {"id": call.id, "name": call.name, "arguments": call.arguments}
    if call.extra:
        row["extra"] = call.extra
    return row


def _assistant_row(
    prepared: PreparedChat,
    model: str,
    content: str,
    calls: list[ToolCall],
    usage: Usage | None,
    hardware: dict[str, Any] | None = None,
    meta: dict[str, Any] | None = None,
    cost_usd: float | None = None,
) -> Message:
    hardware = hardware or {}
    return Message(
        conversation_id=prepared.conversation_id,
        request_id=prepared.request_id,
        role="assistant",
        content=content,
        tool_calls=[_call_row(c) for c in calls] or None,
        model=model,
        tokens_in=usage.tokens_in if usage else None,
        tokens_out=usage.tokens_out if usage else None,
        duration_ms=usage.duration_ms if usage else None,
        gen_ms=usage.gen_ms if usage else None,
        prompt_ms=usage.prompt_ms if usage else None,
        load_ms=usage.load_ms if usage else None,
        cost_usd=cost_usd,
        gpu_percent=hardware.get("gpu_percent"),
        gpu=hardware.get("gpu"),
        meta=meta,
    )


STAT_KEYS = ("tokens_in", "tokens_out", "duration_ms", "gen_ms", "prompt_ms", "load_ms")


async def _hardware(provider: ModelProvider, rung: Rung) -> dict[str, Any] | None:
    """GPU usata da un modello locale (solo se il provider lo sa dire, es. Ollama)."""
    if rung.remote or "agent" in rung.capabilities:
        return None
    probe = getattr(provider, "hardware", None)
    return await probe(rung.model) if probe else None


# Un comando aspetta l'approvazione dell'utente e poi gira: ha più tempo degli altri strumenti.
# Strumenti MCP: possono aspettare la conferma dell'utente, poi la chiamata al servizio.
