from dataclasses import asdict

from fastapi import APIRouter, HTTPException, Request, status
from pydantic import BaseModel

from app.agents.auto import (
    CAP_NEEDED,
    DEFAULT_LADDER,
    AutoOptions,
    cloud_needs_cap,
    load_ladder,
    load_options,
    save_ladder,
    save_options,
)
from app.agents.routing import rung_stats
from app.api.deps import IndexerDep, RegistryDep, SessionDep, reload_watcher
from app.api.schemas import (
    AutoSettings,
    AutoSettingsOut,
    ImageDefaults,
    McpAccessIn,
    McpAccessOut,
    MemorySettingsIO,
    RungStatsOut,
)
from app.db.models import AppSetting
from app.indexer.service import MemorySettings, save_memory_settings
from app.llm.base import ProviderError
from app.security import integrations
from app.services.auto_history import (
    cloud_tokens_today,
    recent_turns,
    spent_this_month,
    spent_today,
)

router = APIRouter(prefix="/settings", tags=["settings"])


@router.get("/memory", response_model=MemorySettingsIO)
async def get_memory(indexer: IndexerDep) -> MemorySettingsIO:
    return MemorySettingsIO(**asdict(await indexer.settings()))


@router.put("/memory", response_model=MemorySettingsIO)
async def put_memory(
    session: SessionDep, indexer: IndexerDep, body: MemorySettingsIO, request: Request
) -> MemorySettingsIO:
    await save_memory_settings(session, MemorySettings(**body.model_dump()))
    reload_watcher(request)  # indice automatico acceso o spento
    return MemorySettingsIO(**asdict(await indexer.settings(session)))


async def _auto_out(session: SessionDep, registry: RegistryDep) -> AutoSettingsOut:
    options = await load_options(session)
    stats = rung_stats(await recent_turns(session))
    try:
        remote = {m.name for m in await registry.list_models() if m.remote}
    except ProviderError:
        remote = set()
    return AutoSettingsOut(
        ladder=await load_ladder(session),
        default_ladder=DEFAULT_LADDER,
        cloud_budget_tokens=options.cloud_budget_tokens,
        cloud_unlimited=options.cloud_unlimited,
        verify_answers=options.verify_answers,
        judge_goal=options.judge_goal,
        stats={k: RungStatsOut(starts=v.starts, successes=v.successes) for k, v in stats.items()},
        cloud_used_today=await cloud_tokens_today(session, remote),
        monthly_limit_usd=options.monthly_limit_usd,
        spent_month_usd=round(await spent_this_month(session), 4),
        spent_today_usd=round(await spent_today(session), 4),
    )


@router.get("/auto", response_model=AutoSettingsOut)
async def get_auto(session: SessionDep, registry: RegistryDep) -> AutoSettingsOut:
    return await _auto_out(session, registry)


@router.put("/auto", response_model=AutoSettingsOut)
async def put_auto(
    session: SessionDep, registry: RegistryDep, body: AutoSettings
) -> AutoSettingsOut:
    options = AutoOptions(
        body.cloud_budget_tokens,
        body.verify_answers,
        body.monthly_limit_usd,
        body.cloud_unlimited,
        body.judge_goal,
    )
    if cloud_needs_cap(options, await load_options(session)):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, CAP_NEEDED)
    # Ogni gradino una volta sola (il primo vince): due volte lo stesso modello è solo un
    # tentativo in più che fallisce allo stesso modo.
    ladder = list(dict.fromkeys(entry.strip() for entry in body.ladder if entry.strip()))
    await save_ladder(session, ladder or list(DEFAULT_LADDER))
    await save_options(session, options)
    return await _auto_out(session, registry)


IMAGE_DEFAULTS_KEY = "image_defaults"


async def load_image_defaults(session: SessionDep) -> ImageDefaults:
    setting = await session.get(AppSetting, IMAGE_DEFAULTS_KEY)
    return ImageDefaults.model_validate(setting.value) if setting else ImageDefaults()


@router.get("/images", response_model=ImageDefaults)
async def get_images(session: SessionDep) -> ImageDefaults:
    return await load_image_defaults(session)


@router.put("/images", response_model=ImageDefaults)
async def put_images(session: SessionDep, body: ImageDefaults) -> ImageDefaults:
    setting = await session.get(AppSetting, IMAGE_DEFAULTS_KEY)
    if setting is None:
        session.add(AppSetting(key=IMAGE_DEFAULTS_KEY, value=body.model_dump()))
    else:
        setting.value = body.model_dump()
    await session.commit()
    return body


async def _remote(registry: RegistryDep) -> set[str]:
    try:
        return {m.name for m in await registry.list_models() if m.remote}
    except ProviderError:
        return set()


@router.get("/auto/benchmark")
async def auto_benchmark(session: SessionDep, registry: RegistryDep) -> dict[str, object]:
    """Come rispondono i gradini della scala, per tipo di richiesta, e l'ordine proposto."""
    from app.services import benchmark

    return await benchmark.report(session, await _remote(registry))


class BenchmarkIn(BaseModel):
    apply: bool = False
    auto_apply: bool | None = None


@router.post("/auto/benchmark")
async def auto_benchmark_apply(
    session: SessionDep, registry: RegistryDep, body: BenchmarkIn
) -> dict[str, object]:
    """Applica l'ordine proposto e/o accende il riordino automatico settimanale."""
    from app.services import benchmark

    if body.auto_apply is not None:
        await benchmark.set_state(session, auto_apply=body.auto_apply)
    if body.apply:
        await benchmark.apply(session, await _remote(registry))
    return await benchmark.report(session, await _remote(registry))


def _mcp_out(
    request: Request, access: integrations.McpAccess, token: str | None = None
) -> McpAccessOut:
    return McpAccessOut(
        enabled=access.enabled,
        has_token=access.token_hash is not None,
        url=f"{str(request.base_url).rstrip('/')}/mcp/",
        token=token,
    )


@router.get("/integrations/mcp", response_model=McpAccessOut)
async def get_mcp_access(session: SessionDep, request: Request) -> McpAccessOut:
    return _mcp_out(request, await integrations.load(session))


@router.put("/integrations/mcp", response_model=McpAccessOut)
async def put_mcp_access(session: SessionDep, request: Request, body: McpAccessIn) -> McpAccessOut:
    """Abilita o spegne il server MCP. Alla prima abilitazione genera il token."""
    access = await integrations.load(session)
    access.enabled = body.enabled
    token = None
    if body.enabled and access.token_hash is None:
        token = integrations.new_token(access)
    await integrations.save(session, access)
    return _mcp_out(request, access, token)


@router.post("/integrations/mcp/token", response_model=McpAccessOut)
async def post_mcp_token(session: SessionDep, request: Request) -> McpAccessOut:
    """Nuovo token: quello di prima smette di valere."""
    access = await integrations.load(session)
    token = integrations.new_token(access)
    await integrations.save(session, access)
    return _mcp_out(request, access, token)
