"""I modelli cloud del server usati da un host: quali, con che tetto, e quanto ha consumato.

Le chiavi restano qui: l'host manda la conversazione, il server chiama il servizio e rimanda la
risposta. Si parla sempre l'API di Ollama, così l'host usa lo stesso client dei modelli locali."""

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import aclosing
from typing import Any, cast

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agents.auto import load_options
from app.db.models import HostUsage
from app.llm.base import (
    ChatMessage,
    ImagePart,
    ModelInfo,
    ProviderError,
    TextDelta,
    ThinkingDelta,
    ToolCall,
    Usage,
)
from app.llm.registry import ModelRegistry
from app.runtime.limits import provider_blocked, provider_of
from app.services.auto_history import month_start, spent_this_month
from app.sharing.store import Host

CHARS_PER_TOKEN = 4
IMAGE_TOKENS = 1_000


async def shareable(registry: ModelRegistry) -> list[ModelInfo]:
    """Modelli di chat nel cloud. Gli agenti (Claude Code, Copilot) no: lavorano sui file."""
    kinds = {slug: p.kind for slug, p in registry.configured.items()}
    return [
        m
        for m in await registry.list_models()
        if m.remote
        and kinds.get(m.provider) in ("openai", "ollama")
        and "completion" in m.capabilities
        and "agent" not in m.capabilities
    ]


async def allowed(registry: ModelRegistry, host: Host) -> list[ModelInfo]:
    return [m for m in await shareable(registry) if m.name in host.cloud_models]


def public_name(ref: str) -> str:
    """`@openrouter/x/y` → `openrouter/x/y`: sull'host diventa `@server-cloud/openrouter/x/y`."""
    return ref.removeprefix("@")


def as_tag(model: ModelInfo) -> dict[str, Any]:
    return {
        "name": public_name(model.name),
        "capabilities": model.capabilities,
        "remote_host": "server",
        "aiorch": {
            "context_length": model.context_length,
            "price_in": model.price_in,
            "price_out": model.price_out,
        },
    }


def has_price(model: ModelInfo) -> bool:
    return model.price_in is not None or model.price_out is not None


async def used(session: AsyncSession, host_id: str) -> tuple[float, int]:
    """(dollari, token dei modelli senza prezzo) di questo mese."""
    mine = (HostUsage.host_id == host_id, HostUsage.created_at >= month_start())
    cost = await session.scalar(select(func.sum(HostUsage.cost_usd)).where(*mine))
    tokens = await session.scalar(
        select(func.sum(HostUsage.tokens_in + HostUsage.tokens_out)).where(
            *mine, HostUsage.cost_usd.is_(None)
        )
    )
    return float(cost or 0), int(tokens or 0)


async def refusal(session: AsyncSession, host: Host, model: ModelInfo) -> str | None:
    """Perché l'host adesso non può usare il modello, o None."""
    usd, tokens = await used(session, host.id)
    if has_price(model):
        if (model.price_in or model.price_out) and usd >= host.monthly_usd:
            return (
                f"tetto di spesa del mese raggiunto per questo computer: {usd:.2f} $ su "
                f"{host.monthly_usd:.2f} $. Si alza sul server, in Impostazioni → Server e host"
            )
    elif tokens >= host.monthly_tokens:
        return (
            f"tetto di token del mese raggiunto per questo computer: {tokens} su "
            f"{host.monthly_tokens}. Si alza sul server, in Impostazioni → Server e host"
        )
    limit = (await load_options(session)).monthly_limit_usd
    if (
        limit > 0
        and (model.price_in or model.price_out)
        and await spent_this_month(session) >= limit
    ):
        return "tetto di spesa del mese raggiunto sul server"
    if blocked := (await provider_blocked(session)).get(provider_of(model.name)):
        return f"soglia del provider raggiunta sul server ({blocked.reason})"
    return None


_MIMES = (("iVBOR", "image/png"), ("R0lG", "image/gif"), ("UklG", "image/webp"))


def _image(data: str) -> ImagePart:
    mime = next((m for start, m in _MIMES if data.startswith(start)), "image/jpeg")
    return ImagePart(mime, data)


def messages_from(raw: list[dict[str, Any]]) -> list[ChatMessage]:
    """Il contrario di `ollama.to_ollama_message`."""
    return [
        ChatMessage(
            role=m["role"],
            content=str(m.get("content") or ""),
            images=tuple(_image(str(i)) for i in m.get("images") or []),
            tool_calls=tuple(
                ToolCall(
                    id=str(c.get("id") or f"call_{n}"),
                    name=str(c["function"]["name"]),
                    arguments=dict(c["function"].get("arguments") or {}),
                    extra=c.get("extra"),
                )
                for n, c in enumerate(m.get("tool_calls") or [])
            ),
            tool_name=m.get("tool_name"),
            tool_call_id=m.get("tool_call_id"),
        )
        for m in raw
    ]


def _line(value: dict[str, Any]) -> bytes:
    return (json.dumps(value, ensure_ascii=False) + "\n").encode()


def _call(call: ToolCall) -> dict[str, Any]:
    out: dict[str, Any] = {
        "id": call.id, "function": {"name": call.name, "arguments": call.arguments}
    }  # fmt: skip
    return out | ({"extra": call.extra} if call.extra else {})


_recording: set[asyncio.Task[None]] = set()


async def _record(
    sessionmaker: async_sessionmaker[AsyncSession],
    host: Host,
    model: ModelInfo,
    tokens_in: int,
    tokens_out: int,
) -> None:
    cost = None
    if has_price(model):
        cost = (tokens_in * (model.price_in or 0) + tokens_out * (model.price_out or 0)) / 1e6
    async with sessionmaker() as session:
        session.add(HostUsage(
            host_id=host.id, model=model.name, tokens_in=tokens_in, tokens_out=tokens_out,
            cost_usd=cost,
        ))  # fmt: skip
        await session.commit()


async def relay(
    sessionmaker: async_sessionmaker[AsyncSession],
    registry: ModelRegistry,
    host: Host,
    model: ModelInfo,
    messages: list[ChatMessage],
    body: dict[str, Any],
) -> AsyncIterator[bytes]:
    """La risposta del servizio, riga per riga come Ollama. Il consumo si segna sempre, anche se
    l'host interrompe: in quel caso il servizio non dice i token e si stimano dal testo."""
    tools = body.get("tools") or None
    sent = sum(len(m.content) + sum(len(str(c.arguments)) for c in m.tool_calls) for m in messages)
    sent += len(json.dumps(tools)) if tools else 0
    images = sum(len(m.images) for m in messages)
    received, usage, refused = 0, None, False
    stream = registry.chat_stream(model.name, messages, think=body.get("think"), tools=tools)
    try:
        async with aclosing(
            cast(Any, stream)
        ):  # se l'host interrompe, si interrompe anche il servizio
            async for event in stream:
                if isinstance(event, Usage):
                    usage = event
                    continue
                message: dict[str, Any] = {"role": "assistant"}
                if isinstance(event, TextDelta):
                    received += len(event.text)
                    message["content"] = event.text
                elif isinstance(event, ThinkingDelta):
                    received += len(event.text)
                    message["thinking"] = event.text
                else:
                    received += len(str(event.call.arguments))
                    message["tool_calls"] = [_call(event.call)]
                yield _line({"message": message})
        done = usage or Usage(None, None, None)
        yield _line({
            "done": True, "prompt_eval_count": done.tokens_in, "eval_count": done.tokens_out,
            "total_duration": (done.duration_ms or 0) * 1_000_000,
            "eval_duration": (done.gen_ms or 0) * 1_000_000,
        })  # fmt: skip
    except ProviderError as exc:
        # Un rifiuto del servizio (chiave, quota) arriva prima di ogni testo e non costa.
        refused = received == 0 and usage is None
        yield _line({"error": str(exc)})
    finally:
        if not refused:
            tokens_in = usage.tokens_in if usage else None
            tokens_out = usage.tokens_out if usage else None
            if tokens_in is None:
                tokens_in = sent // CHARS_PER_TOKEN + images * IMAGE_TOKENS
            if tokens_out is None:
                tokens_out = received // CHARS_PER_TOKEN
            # Un compito a parte: se l'host ha chiuso, questo generatore viene annullato.
            task = asyncio.create_task(_record(sessionmaker, host, model, tokens_in, tokens_out))
            _recording.add(task)
            task.add_done_callback(_recording.discard)
            await asyncio.shield(task)
