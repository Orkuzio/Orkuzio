"""Configurazione iniziale guidata (interfaccia: /benvenuto): cosa c'è già, cosa proporre e, alla
fine, le impostazioni che dipendono dai modelli scelti.

La guida si apre da sola in un'installazione nuova: lo si segna al primo avvio, prima che venga
creato il provider Ollama. Chi aggiorna la vede solo se non ha nessun modello (o da Ctrl+K)."""

from dataclasses import replace
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.auto import load_ladder, parse_entry, save_ladder
from app.db.models import AppSetting, Provider
from app.indexer.service import load_memory_settings, save_memory_settings
from app.llm.base import ModelInfo
from app.llm.registry import discover
from app.services import model_library as lib
from app.services.provider_seed import SEEDED_KEY

SETUP_KEY = "setup"
# (modello, GB da scaricare, memoria della GPU da cui conviene). qwen3:8b è il modello di partenza
# della scala Auto, provato nei benchmark (docs/BENCHMARK_EDITS.md); il 4b è il ripiego leggero.
STARTERS = (("qwen3:8b", 5.2, 7.0), ("qwen3:4b", 2.5, 0.0))
# Senza una GPU nota decide la memoria del computer: sotto questa, il modello leggero.
RAM_FOR_8B_GB = 14
MEMORY_SIZE_GB = 1.2
MAX_CLOUD_RUNGS = 5


async def mark_new_install(session: AsyncSession) -> None:
    """Al primo avvio assoluto (nessun provider mai creato) la guida è da fare."""
    if await session.get(AppSetting, SEEDED_KEY) or await session.get(AppSetting, SETUP_KEY):
        return
    if await session.scalar(select(func.count()).select_from(Provider)):
        return
    session.add(AppSetting(key=SETUP_KEY, value={"state": "pending"}))
    await session.commit()


async def pending(session: AsyncSession) -> bool:
    setting = await session.get(AppSetting, SETUP_KEY)
    return bool(setting and isinstance(setting.value, dict)
                and setting.value.get("state") == "pending")  # fmt: skip


async def never_seen(session: AsyncSession) -> bool:
    return await session.get(AppSetting, SETUP_KEY) is None


def starter_models(vram_gb: float | None, ram_gb: float) -> list[dict[str, Any]]:
    """I modelli locali da proporre; uno solo è consigliato, quello adatto al computer."""
    enough = [
        vram_gb >= need if vram_gb is not None else (not need or ram_gb >= RAM_FOR_8B_GB)
        for _, _, need in STARTERS
    ]
    best = enough.index(True)
    return [{"tag": tag, "size_gb": size, "recommended": i == best}
            for i, (tag, size, _) in enumerate(STARTERS)]  # fmt: skip


async def connect_ollama(session: AsyncSession, default_url: str, base_url: str | None) -> Provider:
    """Rilegge i modelli da Ollama, partito o installato dopo ORKUZIO, anche a un altro indirizzo.
    I modelli già scelti restano; ProviderError se non risponde (e non cambia niente)."""
    provider = await lib.local_ollama(session)
    url = base_url or (provider.base_url if provider else default_url)
    found = await discover("ollama", "Ollama", url, None)
    models = [
        {"id": m.id, "capabilities": m.capabilities, "context_length": m.context_length,
         "remote": m.remote}
        for m in found if "completion" in m.capabilities and not m.remote
    ]  # fmt: skip
    if provider is None:
        provider = Provider(slug="ollama", name="Ollama", kind="ollama", base_url=url,
                            remote=False, enabled=True, models=models)  # fmt: skip
        if await session.scalar(select(Provider).where(Provider.slug == provider.slug)):
            provider.slug = "ollama-locale"
        session.add(provider)
    elif url != provider.base_url or not provider.models:
        provider.base_url, provider.models = url, models
    await session.commit()
    return provider


def starting_ladder(
    ladder: list[str], models: list[ModelInfo], chosen: str | None, normalize: Any
) -> list[str]:
    """La scala Auto con i modelli che ci sono davvero: quello scelto, poi quelli della scala
    predefinita installati, poi il cloud aggiunto nella guida (si usa solo con la conferma)."""
    by_name = {m.name: m for m in models if set(m.capabilities) & {"completion", "agent"}}
    kept = [e for e in ladder if normalize(parse_entry(e)[0]) in by_name]
    local = [m for m in by_name.values() if not m.remote]
    main = by_name.get(normalize(chosen)) if chosen else None
    if main is None and not any(normalize(parse_entry(e)[0]) in {m.name for m in local}
                                for e in kept):  # fmt: skip
        # Nessuna scelta: un locale che usa gli strumenti, altrimenti uno qualsiasi.
        main = next((m for m in local if "tools" in m.capabilities), next(iter(local), None))
    first: list[str] = []
    if main is not None:
        first = [main.name]
        if "thinking" in main.capabilities:
            first.append(f"{main.name}+think")
    cloud = [m.name for m in by_name.values() if m.remote][:MAX_CLOUD_RUNGS]
    return list(dict.fromkeys([*first, *kept, *cloud]))


async def finish(
    session: AsyncSession,
    models: list[ModelInfo],
    chosen: str | None,
    normalize: Any,
    default_embedding: str,
) -> None:
    """Chiude la guida. Sistema scala Auto e modello dei ricordi la prima volta, o quando nella
    scala non c'è più nessun modello disponibile (es. scollegato il server); altrimenti le scelte
    dell'utente restano."""
    ladder = await load_ladder(session)
    available = {m.name for m in models}
    broken = not any(normalize(parse_entry(e)[0]) in available for e in ladder)
    if not await pending(session) and not broken:
        await _done(session)
        return
    if proposed := starting_ladder(ladder, models, chosen, normalize):
        if proposed != ladder:
            await save_ladder(session, proposed)
        memory = await load_memory_settings(session, default_embedding)
        remote = {m.name for m in models if m.remote}
        names = {m.name for m in models}
        first = parse_entry(proposed[0])[0]
        # I ricordi si estraggono in locale: il cloud non lo si sceglie al posto dell'utente.
        if normalize(memory.extraction_model) not in names and normalize(first) not in remote:
            await save_memory_settings(session, replace(memory, extraction_model=first))
    await _done(session)


async def _done(session: AsyncSession) -> None:
    setting = await session.get(AppSetting, SETUP_KEY)
    if setting is None:
        session.add(AppSetting(key=SETUP_KEY, value={"state": "done"}))
    else:
        setting.value = {"state": "done"}
    await session.commit()
