"""Configurazione iniziale guidata: stato, collegamento a Ollama e fine."""

import asyncio
from typing import Any

import psutil
from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from app.api.deps import ProviderDep, RegistryDep, SessionDep, SettingsDep
from app.db.models import Workspace
from app.indexer.service import load_memory_settings
from app.llm.base import ProviderError
from app.llm.registry import discover, split_base_url
from app.services import model_library as lib
from app.services import setup
from app.sharing.store import load_link
from app.system.hardware import gpu_memory_gb

router = APIRouter(prefix="/setup", tags=["setup"])


class OllamaIn(BaseModel):
    base_url: str | None = Field(default=None, max_length=300, pattern=r"^https?://\S+$")


class FinishIn(BaseModel):
    # Il modello locale scelto nella guida: da qui parte la scala Auto.
    model: str | None = Field(default=None, max_length=200)


async def _models(provider: ProviderDep) -> list[Any]:
    try:
        return await provider.list_models()
    except ProviderError:
        return []


@router.get("")
async def get_setup(
    session: SessionDep, provider: ProviderDep, settings: SettingsDep
) -> dict[str, Any]:
    """Cosa c'è già e cosa proporre. Non cambia niente."""
    ollama = await lib.local_ollama(session)
    url = ollama.base_url if ollama else settings.ollama_url
    try:
        found = {m.id for m in await discover("ollama", "Ollama", url, None)}
        reachable = True
    except ProviderError:
        found, reachable = set(), False
    models = [m for m in await _models(provider) if set(m.capabilities) & {"completion", "agent"}]
    memory = (await load_memory_settings(session, settings.embedding_model)).embedding_model
    memory = memory.split("/", 1)[-1] if memory.startswith("@") else memory
    memory_tag = memory if ":" in memory else f"{memory}:latest"
    vram = await asyncio.to_thread(gpu_memory_gb)
    ram = psutil.virtual_memory().total / 1024**3
    host = await load_link(session) is not None
    # Anche chi aggiorna, se non l'ha mai vista e non ha modelli: senza, l'app non risponde.
    lost = not models and not host and await setup.never_seen(session)
    return {
        "pending": lost or await setup.pending(session),
        "host": host,
        "ollama": {"url": url, "reachable": reachable},
        "local_models": [m.name for m in models if not m.remote],
        "cloud_models": [m.name for m in models if m.remote],
        "starters": setup.starter_models(vram, ram),
        "vram_gb": vram,
        "ram_gb": round(ram),
        "memory_model": {
            "tag": memory_tag, "size_gb": setup.MEMORY_SIZE_GB, "installed": memory_tag in found,
        },
        "workspaces": await session.scalar(select(func.count()).select_from(Workspace)) or 0,
    }  # fmt: skip


@router.post("/ollama", status_code=status.HTTP_204_NO_CONTENT)
async def connect_ollama(
    session: SessionDep, registry: RegistryDep, settings: SettingsDep, body: OllamaIn
) -> None:
    """Cerca Ollama (installato o avviato dopo ORKUZIO) e ne aggiunge i modelli."""
    url = split_base_url(body.base_url) if body.base_url else None
    try:
        await setup.connect_ollama(session, settings.ollama_url, url)
    except ProviderError as exc:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(exc)) from exc
    await registry.reload(session)


@router.post("/finish", status_code=status.HTTP_204_NO_CONTENT)
async def finish(
    session: SessionDep, provider: ProviderDep, settings: SettingsDep, body: FinishIn
) -> None:
    """Fine della guida (o «Salta»): la scala Auto parte dai modelli che ci sono davvero."""
    normalize = getattr(provider, "normalize", lambda ref: ref)
    await setup.finish(
        session, await _models(provider), body.model, normalize, settings.embedding_model
    )
