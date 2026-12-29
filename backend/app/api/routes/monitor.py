"""Model Monitor: hardware, modelli caricati, velocità e costi."""

import asyncio
from typing import Literal

from fastapi import APIRouter
from pydantic import BaseModel, Field

from app.agents.auto import load_options
from app.api.deps import RegistryDep, SessionDep
from app.llm.ollama import OllamaProvider
from app.services import writer_policy
from app.services.auto_history import spent_this_month, spent_today
from app.services.model_outcomes import outcomes as model_outcomes
from app.system import monitor
from app.system.hardware import is_this_machine

router = APIRouter(prefix="/monitor", tags=["monitor"])


@router.get("/live")
async def live(registry: RegistryDep) -> dict[str, object]:
    """Ciò che cambia di secondo in secondo: GPU, CPU, RAM e modelli in memoria."""
    servers = [
        (p.slug, p.base_url, {})
        for p in registry.configured.values()
        if isinstance(p.client, OllamaProvider) and not p.client.cloud
    ]
    hardware, loaded = await asyncio.gather(
        asyncio.to_thread(monitor.system), monitor.gather_loaded(servers)
    )
    for server in loaded:
        # La GPU letta qui è di questa macchina: si dice se il server Ollama è qui.
        server["this_machine"] = is_this_machine(str(server["base_url"]))
    return {"system": hardware, "ollama": loaded}


@router.get("/usage")
async def usage(session: SessionDep, registry: RegistryDep, days: int = 7) -> dict[str, object]:
    """Velocità e costi per modello, costi per giorno e tetto di spesa."""
    options = await load_options(session)
    return {
        "models": await monitor.performance(session, max(1, min(days, 90)), registry.normalize),
        "daily": await monitor.daily_costs(session, 30),
        "spent_today_usd": round(await spent_today(session), 6),
        "spent_month_usd": round(await spent_this_month(session), 6),
        "monthly_limit_usd": options.monthly_limit_usd,
    }


class WriterChange(BaseModel):
    model: str = Field(min_length=1, max_length=200)
    action: Literal["exclude", "restore", "keep"]


@router.get("/writers")
async def writers(session: SessionDep) -> dict[str, list[str]]:
    """I modelli tolti dalla scrittura del codice."""
    return {"excluded": (await writer_policy.load(session)).excluded}


@router.post("/writers")
async def change_writer(session: SessionDep, body: WriterChange) -> dict[str, list[str]]:
    """La risposta a un avviso (togli, tieni) o il ripensamento (rimetti)."""
    return {"excluded": (await writer_policy.change(session, body.model, body.action)).excluded}


@router.get("/outcomes")
async def outcomes(session: SessionDep, registry: RegistryDep, days: int = 30) -> dict[str, object]:
    """Quale modello riesce a scrivere codice al tavolo, per tipo di lavoro."""
    days = max(1, min(days, 90))
    types = await model_outcomes(session, days, registry.normalize, registry.is_remote)
    return {"days": days, "types": types}
