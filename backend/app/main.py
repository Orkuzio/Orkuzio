import logging
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import timedelta

from fastapi import Depends, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from qdrant_client import AsyncQdrantClient
from sqlalchemy import text

from app.api.deps import RegistryDep, SessionDep, require_token
from app.api.routes import (
    activity,
    admin,
    assistant,
    attachments,
    audio,
    chat,
    conversations,
    dashboard,
    limits,
    mcp_servers,
    models,
    node,
    proposals,
    providers,
    routines,
    setup,
    specialists,
    teams,
    trace,
    updates,
    workspaces,
)
from app.api.routes import (
    auth as auth_routes,
)
from app.api.routes import (
    memory as memory_routes,
)
from app.api.routes import (
    monitor as monitor_routes,
)
from app.api.routes import (
    settings as settings_routes,
)
from app.api.routes import (
    work as work_routes,
)
from app.config import get_settings
from app.db.models import AppSetting
from app.db.session import get_sessionmaker
from app.indexer.service import Indexer, set_indexer
from app.indexer.watcher import Watcher
from app.llm.registry import ModelRegistry
from app.mcp_client.manager import McpManager, set_mcp
from app.mcp_server import mcp, mcp_app
from app.memory.service import Memory, set_memory
from app.services import run_titles
from app.services import setup as setup_guide
from app.services.jobs import JobRunner, set_jobs
from app.services.provider_seed import seed_comfyui, seed_default_providers
from app.sharing import store as sharing_store
from app.sharing.gateway import SharingServer, create_gateway

log = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    registry = ModelRegistry()
    try:
        async with get_sessionmaker()() as session:
            await setup_guide.mark_new_install(session)
            await seed_default_providers(session, get_settings().ollama_url)
            await seed_comfyui(session, get_settings().comfyui_url)
            await registry.reload(session)
            # Specialisti: i profili storici e quelli predefiniti, poi il registro in memoria.
            from app.agents.specialists import load_registry, seed_specialists

            await seed_specialists(session)
            await load_registry(session)
    except Exception:  # noqa: BLE001 — senza DB si parte comunque, senza provider
        log.exception("Provider configurati non caricati")
    app.state.provider = registry
    settings = get_settings()
    indexer = Indexer(
        registry, get_sessionmaker(), AsyncQdrantClient(url=settings.qdrant_url),
        settings.embedding_model,
    )  # fmt: skip
    set_indexer(indexer)
    app.state.indexer = indexer
    memory = Memory(indexer, get_sessionmaker())
    set_memory(memory)
    app.state.memory = memory
    jobs = JobRunner(get_sessionmaker())
    register_jobs(jobs, indexer, memory)
    app.state.jobs = jobs
    try:
        # Arresto di emergenza rimasto attivo da prima del riavvio: la coda resta in pausa.
        from app.security import policy

        async with get_sessionmaker()() as session:
            if (await policy.load_stop(session)).get("active"):
                jobs.paused = True
                log.warning("Arresto di emergenza attivo: coda dei lavori in pausa")
        # Azioni esterne rimaste a metà (il processo si è fermato durante la chiamata): esito
        # incerto, prima che lavori e routine ripartano.
        from app.services.tool_calls import mark_interrupted_at_startup

        if n := await mark_interrupted_at_startup(get_sessionmaker()):
            log.warning("%d azioni esterne con esito incerto da rivedere in Attività", n)
        await jobs.start()
        set_jobs(jobs)
        # Le conversazioni già fatte entrano nella memoria in background.
        await jobs.enqueue("backfill_turns", key="all", max_attempts=2)
        # Titoli brevi per i lavori che non ce l'hanno.
        await jobs.enqueue(run_titles.JOB, key="all", max_attempts=2)
        # Controllo dei ricordi una volta al giorno (codice, doppioni, ricordi mai usati).
        from app.memory import hygiene

        hygiene.schedule_next(jobs, await hygiene.last_report(get_sessionmaker()))
        await _schedule_routines(jobs)
        # Assistente proattivo: in calendario solo se l'utente l'ha acceso.
        from app.assistant import service as assistant

        await assistant.schedule(get_sessionmaker(), jobs)
        await jobs.enqueue("auto_benchmark", key="weekly", delay_s=3600, max_attempts=2)
    except Exception:  # noqa: BLE001 — senza DB niente coda: i lavori girano come task
        log.exception("Coda dei lavori non avviata")
    # Lavori del tavolo in background; quelli rimasti a metà (riavvio) riprendono.
    from app.services.team.manager import TeamRunManager, set_manager

    team_runs = TeamRunManager(
        registry, get_sessionmaker(), num_ctx=settings.agent_num_ctx,
        max_steps=settings.team_agent_max_steps, max_tokens=settings.team_run_max_tokens,
        max_tasks=settings.team_run_max_tasks,
    )  # fmt: skip
    app.state.team_runs = team_runs
    set_manager(team_runs)
    try:
        from app.security import policy

        await team_runs.resume_all(emergency_stop=policy.stop_active())
    except Exception:  # noqa: BLE001 — senza DB non c'è niente da riprendere
        log.exception("Lavori del tavolo non ripresi")
    # Routine a evento (nuovo commit, file cambiati): un controllo al minuto.
    from app.services.routine_triggers import RoutineTriggers

    triggers = RoutineTriggers(get_sessionmaker(), jobs)
    triggers.start()
    watcher = Watcher(indexer)
    watcher.start()
    app.state.watcher = watcher
    mcp_clients = McpManager(get_sessionmaker())  # server MCP esterni collegati
    mcp_clients.start()
    set_mcp(mcp_clients)
    # Condivisione dei modelli con gli host: un ascolto a parte, solo se abilitata.
    sharing = SharingServer(
        create_gateway(get_sessionmaker(), registry), settings.share_host, settings.share_port
    )
    app.state.sharing = sharing
    try:
        async with get_sessionmaker()() as session:
            if (await sharing_store.load_sharing(session)).enabled:
                await sharing.start()
    except Exception:  # noqa: BLE001 — porta occupata o senza DB: il resto parte lo stesso
        log.exception("Condivisione dei modelli non avviata")
    async with mcp.session_manager.run():  # server MCP montato su /mcp
        yield
    await sharing.stop()
    # Prima di chiudere provider e DB: i lavori del tavolo si interrompono restando «running».
    await team_runs.shutdown()
    set_manager(None)
    await triggers.stop()
    set_mcp(None)
    await mcp_clients.aclose()
    set_jobs(None)
    await jobs.stop()
    await watcher.stop()
    set_memory(None)
    set_indexer(None)
    await indexer.aclose()
    await registry.aclose()


async def _schedule_routines(jobs: JobRunner) -> None:
    """All'avvio: ogni routine attiva ha la sua prossima esecuzione in coda."""
    from sqlalchemy import select

    from app.db.models import Routine
    from app.services import routines

    async with get_sessionmaker()() as session:
        for routine in await session.scalars(select(Routine).where(Routine.enabled.is_(True))):
            due = routine.next_run_at
            if due is None or due.astimezone() < routines._local_now() - timedelta(hours=12):  # noqa: SLF001
                routine.next_run_at = routines.next_run(routine)
            routines.schedule(jobs, routine)
        await session.commit()


def register_jobs(jobs: JobRunner, indexer: Indexer, memory: Memory) -> None:
    """Cosa fa ogni tipo di lavoro della coda."""

    async def index_workspace(payload: dict[str, object]) -> None:
        await indexer.index_workspace(uuid.UUID(str(payload["workspace_id"])))

    async def index_turn(payload: dict[str, object]) -> None:
        if (await indexer.settings()).conversation_memory:
            await indexer.index_turn(uuid.UUID(str(payload["message_id"])))

    async def extract_memory(payload: dict[str, object]) -> None:
        await memory.extract_conversation(uuid.UUID(str(payload["conversation_id"])))

    async def backfill_turns(_payload: dict[str, object]) -> None:
        if (await indexer.settings()).conversation_memory:
            done = await indexer.backfill_turns()
            if done:
                log.info("Memoria: %d risposte passate indicizzate", done)

    async def write_run_titles(_payload: dict[str, object]) -> None:
        if done := await run_titles.fill(jobs.sessionmaker, indexer.provider):
            log.info("Cronologia: %d lavori con un titolo breve", done)

    jobs.register(run_titles.JOB, write_run_titles)
    jobs.register("index_workspace", index_workspace)
    jobs.register("index_turn", index_turn)
    jobs.register("extract_memory", extract_memory)
    jobs.register("backfill_turns", backfill_turns)

    async def memory_hygiene(_payload: dict[str, object]) -> None:
        from app.memory import hygiene

        try:
            await hygiene.run(memory)
        finally:
            hygiene.schedule_next(jobs, await hygiene.last_report(memory.sessionmaker))

    jobs.register("memory_hygiene", memory_hygiene)

    async def routine_run(payload: dict[str, object]) -> None:
        from app.services import routines

        settings = get_settings()
        await routines.run(
            uuid.UUID(str(payload["routine_id"])), get_sessionmaker(), indexer.provider,
            default_model=settings.default_model, num_ctx=settings.agent_num_ctx,
            max_steps=settings.agent_max_steps, reason=str(payload.get("reason") or ""),
        )  # fmt: skip

    jobs.register("routine_run", routine_run)

    async def assistant_briefing(_payload: dict[str, object]) -> None:
        """Assistente proattivo: solo se acceso (spento di default)."""
        from app.assistant import service as assistant

        await assistant.run_job(get_sessionmaker(), jobs)

    jobs.register("assistant_briefing", assistant_briefing)

    async def auto_benchmark(_payload: dict[str, object]) -> None:
        """Una volta alla settimana, se attivo: la scala Auto riordinata dai dati reali."""
        from app.services import benchmark

        try:
            async with get_sessionmaker()() as session:
                state = await session.get(AppSetting, benchmark.SETTING_KEY)
                if state is not None and (state.value or {}).get("auto_apply"):
                    try:
                        remote = {m.name for m in await indexer.provider.list_models() if m.remote}
                    except Exception:  # noqa: BLE001
                        remote = set()
                    await benchmark.apply(session, remote)
        finally:
            jobs.schedule("auto_benchmark", {}, key="weekly", delay_s=7 * 86_400, max_attempts=2)

    jobs.register("auto_benchmark", auto_benchmark)


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(title="ORKUZIO", version="0.1.0", lifespan=lifespan)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.get("/health/live", tags=["health"])
    async def live() -> dict[str, str]:
        """Il server è partito. Non contatta nessuno: l'app desktop la chiede all'avvio, e con
        `/health` un Ollama assente o lento (su Windows circa 2 s) lo farebbe sembrare fermo."""
        return {"status": "ok"}

    @app.get("/health", tags=["health"])
    async def health(session: SessionDep, registry: RegistryDep) -> dict[str, object]:
        result: dict[str, object] = {"status": "ok", "db": "ok"}
        try:
            await session.execute(text("SELECT 1"))
        except Exception as exc:  # noqa: BLE001 — health check riporta qualsiasi errore
            result |= {"status": "degraded", "db": str(exc)}
        providers = await registry.health()
        result["providers"] = providers
        if any(state != "ok" for state in providers.values()):
            result["status"] = "degraded"
        return result

    protected = [Depends(require_token)]
    routers = (
        activity, admin, assistant, attachments, audio, auth_routes, chat, conversations, dashboard,
        limits,
        mcp_servers,
        memory_routes, models, monitor_routes, node, proposals, providers, routines,
        settings_routes, setup, specialists, teams, trace, updates,
        work_routes,
        workspaces,
    )  # fmt: skip
    for module in routers:
        app.include_router(module.router, dependencies=protected)
    app.mount("/mcp", mcp_app())
    return app


app = create_app()
