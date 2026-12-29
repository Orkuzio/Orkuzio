"""Primo avvio: crea il provider Ollama dall'indirizzo in configurazione (AIORCH_OLLAMA_URL).

Viene fatto una sola volta: se l'utente poi elimina o cambia il provider dalle impostazioni,
la scelta resta. Il flag è salvato in app_settings.
"""

import logging

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import AppSetting, Provider
from app.llm.base import ProviderError
from app.llm.registry import discover

SEEDED_KEY = "providers_seeded"
COMFY_SEEDED_KEY = "comfyui_seeded"
log = logging.getLogger(__name__)


async def seed_default_providers(session: AsyncSession, ollama_url: str) -> Provider | None:
    if await session.get(AppSetting, SEEDED_KEY) is not None:
        return None
    if (await session.scalar(select(func.count()).select_from(Provider))) or 0:
        session.add(AppSetting(key=SEEDED_KEY, value=True))
        await session.commit()
        return None
    try:
        found = await discover("ollama", "Ollama", ollama_url, None)
    except ProviderError:
        log.warning("Ollama non raggiungibile su %s: provider creato senza modelli", ollama_url)
        found = []
    provider = Provider(
        slug="ollama",
        name="Ollama",
        kind="ollama",
        base_url=ollama_url,
        remote=False,
        enabled=True,
        # Tutti i modelli di chat installati: l'utente toglie quelli che non vuole.
        models=[
            {
                "id": m.id,
                "capabilities": m.capabilities,
                "context_length": m.context_length,
                "remote": m.remote,
            }
            for m in found
            if "completion" in m.capabilities and not m.remote
        ],  # fmt: skip
    )
    session.add(provider)
    session.add(AppSetting(key=SEEDED_KEY, value=True))
    await session.commit()
    return provider


async def seed_comfyui(session: AsyncSession, comfyui_url: str) -> Provider | None:
    """Primo avvio con ComfyUI raggiungibile: lo aggiunge come provider di immagini.
    Una sola volta, come per Ollama: poi si gestisce dalle impostazioni."""
    if await session.get(AppSetting, COMFY_SEEDED_KEY) is not None:
        return None
    try:
        found = await discover("comfyui", "ComfyUI", comfyui_url, None)
    except ProviderError:
        return None  # non raggiungibile: si riprova al prossimo avvio
    session.add(AppSetting(key=COMFY_SEEDED_KEY, value=True))
    if await session.scalar(select(Provider).where(Provider.kind == "comfyui")):
        await session.commit()
        return None
    provider = Provider(
        slug="comfyui",
        name="ComfyUI",
        kind="comfyui",
        base_url=comfyui_url,
        remote=False,
        enabled=True,
        models=[
            {"id": m.id, "capabilities": m.capabilities, "context_length": None, "remote": False}
            for m in found
        ],
    )
    session.add(provider)
    await session.commit()
    return provider
