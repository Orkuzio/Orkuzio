import asyncio
from collections.abc import AsyncIterator
from typing import Any

from fastapi import APIRouter, HTTPException, status
from fastapi.sse import EventSourceResponse, ServerSentEvent
from pydantic import BaseModel, Field

from app.api.deps import ProviderDep, RegistryDep, SessionDep, SessionmakerDep, SettingsDep
from app.api.schemas import ModelOut, ModelsOut
from app.llm.base import ProviderError

router = APIRouter(prefix="/models", tags=["models"])


@router.get("", response_model=ModelsOut)
async def list_models(
    provider: ProviderDep, settings: SettingsDep, capability: str = "completion"
) -> ModelsOut:
    """Modelli con una capability: di default quelli di testo ("completion"); con
    capability=image_generation quelli che generano immagini."""
    try:
        models = await provider.list_models()
    except ProviderError as exc:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(exc)) from exc
    # Gli embedding (es. bge-m3) servono all'indexer e restano sempre fuori.
    chat_models = [m for m in models if capability in m.capabilities]
    return ModelsOut(
        default=settings.default_model,
        models=[ModelOut(**vars(m)) for m in sorted(chat_models, key=lambda m: m.name)],
    )


# --- modelli consigliati dalla libreria di Ollama -----------------------------------------


class PullIn(BaseModel):
    model: str = Field(
        min_length=1, max_length=200, pattern=r"^[a-z0-9][a-z0-9._/-]*:[A-Za-z0-9._-]+$"
    )
    # Dopo l'installazione parte il benchmark (minuti di GPU): non nella configurazione iniziale.
    bench: bool = True


@router.get("/library")
async def library(session: SessionDep, refresh: bool = False) -> dict[str, Any]:
    """Modelli con strumenti consigliati dalla libreria di Ollama per la GPU di questa macchina,
    con: già installato, nella scala Auto, risultato del benchmark e posizione suggerita."""
    from app.llm.library import catalog
    from app.services import model_library as lib
    from app.system.hardware import gpu_memory_gb

    data = await catalog(await asyncio.to_thread(gpu_memory_gb), refresh=refresh)
    provider = await lib.local_ollama(session)
    installed = await lib.installed_models(provider) if provider else set()
    ladder = await lib.ladder_view(session)
    scores = await lib.results(session)
    items = []
    for item in data["items"]:
        tag = item.get("tag")
        items.append({
            **item,
            "installed": bool(tag) and tag in installed,
            "in_ladder": bool(tag) and f"@ollama/{tag}" in ladder,
            "bench": scores.get(tag) if tag else None,
            "bench_state": lib.bench_state(tag) if tag else None,
            "suggestion": lib.suggest_position(ladder, scores, tag) if tag and tag in scores
            else None,
            "chats": lib.chats(provider, tag) if provider and tag else True,
        })  # fmt: skip
    return {**data, "items": items, "ladder": ladder, "can_install": provider is not None,
            "benchmarks": scores,
            "recommended": lib.recommended_ladder(ladder, scores)}  # fmt: skip


@router.post("/library/pull", response_class=EventSourceResponse)
async def pull_model(
    session: SessionDep, sessionmaker: SessionmakerDep, registry: RegistryDep, body: PullIn
) -> AsyncIterator[ServerSentEvent]:
    """Installa un modello sul server Ollama locale (avanzamento come eventi), lo aggiunge ai
    modelli del provider e avvia il benchmark delle modifiche."""
    from app.services import model_library as lib

    provider = await lib.local_ollama(session)
    if provider is None:
        yield ServerSentEvent(event="error", data={"message": "Nessun provider Ollama locale"})
        return
    async for step in lib.pull(provider, body.model):
        if step.get("status") == "error":
            yield ServerSentEvent(event="error", data={"message": step.get("error")})
            return
        yield ServerSentEvent(event="progress", data=step)
    entry = await lib.add_to_provider(session, provider, body.model)
    if entry is None:
        yield ServerSentEvent(
            event="error", data={"message": "Installato, ma Ollama non lo elenca"}
        )
        return
    await registry.reload(session)
    if not set(entry["capabilities"]) & {"completion", "agent"}:
        lib.mark(body.model, lib.NO_CHAT)  # niente benchmark: non risponderebbe
        yield ServerSentEvent(event="done", data={"model": body.model, "bench": lib.NO_CHAT})
        return
    if not body.bench:
        yield ServerSentEvent(event="done", data={"model": body.model, "bench": None})
        return
    lib.start_bench(sessionmaker, provider.base_url, body.model)
    yield ServerSentEvent(event="done", data={"model": body.model, "bench": "in corso"})


class LadderApplyIn(BaseModel):
    # La scala vista quando si è letta la proposta: se nel frattempo è cambiata, non si applica.
    current: list[str]


async def _health(session: SessionDep, provider: ProviderDep) -> dict[str, Any] | None:
    from app.agents.auto import load_ladder
    from app.services import model_library as lib

    normalize = getattr(provider, "normalize", lambda ref: ref)
    try:
        models = await provider.list_models()
    except ProviderError:
        return None  # senza l'elenco dei modelli non si giudica niente
    caps = {m.name: set(m.capabilities) for m in models}
    ladder = await load_ladder(session)
    caps_of: dict[str, set[str]] = {}
    for entry in ladder:
        base = entry.removesuffix("+think")
        if (name := normalize(base)) in caps:
            caps_of[base] = caps[name]
    # Modelli remoti configurati ma fuori dalla scala (per i suggerimenti).
    in_ladder = {normalize(e.removesuffix("+think")) for e in ladder}
    outside = {m.name: set(m.capabilities) for m in models
               if m.remote and m.name not in in_ladder}  # fmt: skip
    remote_names = {m.name for m in models if m.remote}
    remote = {e.removesuffix("+think") for e in ladder
              if normalize(e.removesuffix("+think")) in remote_names}  # fmt: skip
    from app.runtime import model_health

    blocked = {
        e.removesuffix("+think"): b
        for e in ladder
        if (b := model_health.blocked(normalize(e.removesuffix("+think")))) is not None
    }
    return lib.ladder_health(ladder, await lib.results(session), caps_of, outside, remote, blocked)


class LadderIn(BaseModel):
    ladder: list[str] = Field(min_length=1, max_length=40)


@router.post("/ladder-optimize")
async def optimize_ladder(
    session: SessionDep, provider: ProviderDep, body: LadderIn
) -> dict[str, Any]:
    """«Ottimizza» della scala Auto: l'ordine proposto per la scala data (non salva niente)."""
    from app.services import model_library as lib

    normalize = getattr(provider, "normalize", lambda ref: ref)
    try:
        models = await provider.list_models()
    except ProviderError as exc:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(exc)) from exc
    by_name = {m.name: m for m in models}
    caps_of: dict[str, set[str]] = {}
    remote: set[str] = set()
    prices: dict[str, float | None] = {}
    for entry in body.ladder:
        base = entry.removesuffix("+think")
        info = by_name.get(normalize(base))
        if info is None:
            continue
        caps_of[base] = set(info.capabilities)
        if info.remote:
            remote.add(base)
        known = [p for p in (info.price_in, info.price_out) if p is not None]
        prices[base] = sum(known) if known else None
    return lib.optimize_ladder(body.ladder, await lib.results(session), caps_of, remote, prices)


@router.get("/ladder-health")
async def ladder_health(session: SessionDep, provider: ProviderDep) -> dict[str, Any]:
    """Problemi della scala Auto e la proposta per correggerla (l'app avvisa da sola)."""
    health = await _health(session, provider)
    return {"healthy": health is None,
            **(health or {"issues": [], "ladder": [], "current": [], "changed": False,
                          "hints": []})}  # fmt: skip


@router.post("/ladder-health/apply")
async def apply_ladder_health(
    session: SessionDep, provider: ProviderDep, body: LadderApplyIn
) -> dict[str, Any]:
    """Applica la scala proposta (calcolata qui, non mandata dal browser)."""
    from app.agents.auto import save_ladder

    health = await _health(session, provider)
    if health is None or not health["changed"]:
        return {"ladder": body.current, "applied": False}
    if health["current"] != body.current:
        raise HTTPException(status.HTTP_409_CONFLICT, "La scala è cambiata: ricarica la proposta")
    await save_ladder(session, health["ladder"])
    return {"ladder": health["ladder"], "applied": True}


@router.post("/library/bench", status_code=status.HTTP_202_ACCEPTED)
async def bench_model(session: SessionDep, sessionmaker: SessionmakerDep, body: PullIn) -> dict:
    """Benchmark delle modifiche su un modello già installato (in background)."""
    from app.services import model_library as lib

    provider = await lib.local_ollama(session)
    if provider is None:
        raise HTTPException(status.HTTP_409_CONFLICT, "Nessun provider Ollama locale")
    if not lib.chats(provider, body.model):
        lib.mark(body.model, lib.NO_CHAT)
        return {"model": body.model, "bench": lib.NO_CHAT}
    lib.start_bench(sessionmaker, provider.base_url, body.model)
    return {"model": body.model, "bench": "in corso"}
