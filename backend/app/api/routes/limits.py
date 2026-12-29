"""Limiti e consumi (Q3): la gerarchia dei limiti e il registro, in un punto."""

from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel, Field

from app.agents.auto import load_options
from app.api.deps import SessionDep, SettingsDep
from app.db.models import AppSetting
from app.runtime.limits import PROVIDER_LIMITS_KEY, provider_limits, provider_usage
from app.services.auto_history import cloud_tokens_today, spent_this_month

router = APIRouter(prefix="/limits", tags=["limits"])


class ProviderLimit(BaseModel):
    monthly_usd: float | None = Field(default=None, ge=0)
    monthly_tokens: int | None = Field(default=None, ge=0)


@router.get("")
async def limits(session: SessionDep, settings: SettingsDep) -> dict[str, Any]:
    """Tutti i livelli con limite e consumo. Il registro è sempre aggiornato, anche senza limiti."""
    options = await load_options(session)
    usage = await provider_usage(session)
    thresholds = await provider_limits(session)
    remote = set(await _remote_models(session))
    return {
        "global": {
            "monthly_cost_usd": {"used": round(await spent_this_month(session), 4),
                                 "limit": options.monthly_limit_usd or None},
            "daily_cloud_tokens": {"used": await cloud_tokens_today(session, remote),
                                   "limit": options.cloud_budget_tokens or None,
                                   "unlimited": options.cloud_unlimited},
        },
        "run": {"tokens": settings.team_run_max_tokens, "minutes": settings.team_run_max_minutes,
                "cost_usd": settings.team_run_max_cost_usd, "tasks": settings.team_run_max_tasks},
        "task": {"attempts": settings.team_task_max_attempts},
        "execution": {"steps": settings.agent_max_steps,
                      "tokens": settings.agent_max_execution_tokens,
                      "minutes": settings.agent_max_execution_minutes,
                      "output_tokens": settings.agent_max_output_tokens},
        "providers": [
            {"slug": slug, **used, "limits": thresholds.get(slug) or {}}
            for slug, used in sorted({**{s: {} for s in thresholds}, **usage}.items())
        ],
    }  # fmt: skip


async def _remote_models(session: SessionDep) -> list[str]:
    from sqlalchemy import select

    from app.db.models import Provider

    out: list[str] = []
    for provider in await session.scalars(select(Provider).where(Provider.remote.is_(True))):
        out += [f"@{provider.slug}/{m.get('id')}" for m in provider.models or []]
    return out


@router.put("/providers")
async def set_provider_limits(
    body: dict[str, ProviderLimit], session: SessionDep
) -> dict[str, dict[str, float]]:
    """Soglie del mese per provider (facoltative): senza valori la soglia si toglie."""
    value = {
        slug: {k: v for k, v in limit.model_dump().items() if v}
        for slug, limit in body.items()
        if any(v for v in limit.model_dump().values())
    }
    row = await session.get(AppSetting, PROVIDER_LIMITS_KEY)
    if row is None:
        session.add(AppSetting(key=PROVIDER_LIMITS_KEY, value=value))
    else:
        row.value = value
    await session.commit()
    return value
