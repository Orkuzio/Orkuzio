"""Limiti e registro dei consumi (Q3): una gerarchia, un modulo, motivi uniformi.

Livelli, dal più ampio, e dove si controllano:

- **Globale:** tetto di spesa del mese e budget cloud del giorno (scala Auto);
- **Run:** token, tempo di questa esecuzione, costo, compiti (`execute_run` → `check_run`);
- **Task:** tentativi complessivi, 3 (`_run_task` → `check_task`);
- **Execution:** passi, token e tempo di un giro dell'agente (`stream_reply` →
  `check_execution`);
- **Provider:** consumi del mese, soglie facoltative e spente di default (scala Auto →
  `provider_blocked`).

Il **registro dei consumi** è sempre aggiornato, anche senza limiti attivi: ogni passo del modello
è un messaggio con token, costo, durata e modello (`@provider/modello`); il lavoro somma i suoi
compiti (`team_runs.state.usage`), il compito i suoi tentativi (`attempts[].usage`), il provider
i messaggi del mese. Ogni blocco ha lo stesso formato:
«Budget esaurito: livello Task — tentativi 3/3».
"""

import re
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import AppSetting, HostUsage, Message

PROVIDER_LIMITS_KEY = "provider_limits"
REF = re.compile(r"^@(?P<slug>[a-z0-9][a-z0-9-]*)/")
# Esiti di un tentativo che consumano il budget del compito; «interrupted» (riavvio) no: la
# ripresa tecnica continua lo stesso tentativo.
COUNTED_ATTEMPTS = ("done", "error", "stopped", "running")


@dataclass(frozen=True)
class Exceeded:
    level: str  # Globale | Run | Task | Execution | Provider
    what: str  # token | tempo | costo | compiti | tentativi | passi
    used: float
    limit: float

    @property
    def reason(self) -> str:
        return f"Budget esaurito: livello {self.level} — {self.what} {fmt(self.what, self.used)}/{fmt(self.what, self.limit)}"  # noqa: E501

    def as_dict(self) -> dict[str, Any]:
        return {"level": self.level, "what": self.what, "used": self.used, "limit": self.limit,
                "reason": self.reason}  # fmt: skip


def fmt(what: str, value: float) -> str:
    if what == "costo":
        return f"${value:.2f}"
    if what == "tempo":
        return f"{value:.0f} min"
    return f"{int(value):,}".replace(",", ".")


def provider_of(model: str | None) -> str:
    match = REF.match(model or "")
    return match["slug"] if match else "locale"


# --- Task ---------------------------------------------------------------------------------


def attempts_used(attempts: list[dict[str, Any]] | None) -> int:
    return sum(1 for a in attempts or [] if a.get("status") in COUNTED_ATTEMPTS)


def check_task(attempts: list[dict[str, Any]] | None, limit: int) -> Exceeded | None:
    """Prima di un nuovo tentativo: ci sta ancora nel budget del compito?"""
    used = attempts_used(attempts)
    return Exceeded("Task", "tentativi", used, limit) if limit and used >= limit else None


# --- Execution ------------------------------------------------------------------------------


def check_execution(
    *, steps: int, max_steps: int, tokens: int, max_tokens: int, minutes: float, max_minutes: int
) -> Exceeded | None:
    """Prima di un nuovo passo del modello."""
    if max_tokens and tokens >= max_tokens:
        return Exceeded("Execution", "token", tokens, max_tokens)
    if max_minutes and minutes >= max_minutes:
        return Exceeded("Execution", "tempo", minutes, max_minutes)
    if max_steps and steps >= max_steps:
        return Exceeded("Execution", "passi", steps, max_steps)
    return None


# --- Run ------------------------------------------------------------------------------------


@dataclass
class RunUsage:
    tokens: int = 0
    cost_usd: float = 0.0
    minutes: float = 0.0
    tasks: int = 0

    def as_dict(self, limits: dict[str, float]) -> dict[str, Any]:
        return {
            "tokens": self.tokens, "cost_usd": round(self.cost_usd, 6),
            "minutes": round(self.minutes, 1), "tasks": self.tasks, "limits": limits,
        }  # fmt: skip


def check_run(usage: RunUsage, limits: dict[str, float]) -> Exceeded | None:
    if limits.get("tokens") and usage.tokens >= limits["tokens"]:
        return Exceeded("Run", "token", usage.tokens, limits["tokens"])
    if limits.get("minutes") and usage.minutes >= limits["minutes"]:
        return Exceeded("Run", "tempo", usage.minutes, limits["minutes"])
    if limits.get("cost_usd") and usage.cost_usd >= limits["cost_usd"]:
        return Exceeded("Run", "costo", usage.cost_usd, limits["cost_usd"])
    return None


# --- Provider -------------------------------------------------------------------------------


def _month_start() -> datetime:
    today = datetime.now(UTC).date()
    return datetime(today.year, today.month, 1, tzinfo=UTC)


async def provider_usage(session: AsyncSession) -> dict[str, dict[str, float]]:
    """Consumi del mese per provider, dal registro (i messaggi del modello)."""
    rows = await session.execute(
        select(Message.model, func.sum(Message.tokens_in), func.sum(Message.tokens_out),
               func.sum(Message.cost_usd), func.count())
        .where(Message.role == "assistant", Message.created_at >= _month_start())
        .group_by(Message.model)
    )  # fmt: skip
    hosts = await session.execute(
        select(HostUsage.model, func.sum(HostUsage.tokens_in), func.sum(HostUsage.tokens_out),
               func.sum(HostUsage.cost_usd), func.count())
        .where(HostUsage.created_at >= _month_start())
        .group_by(HostUsage.model)
    )  # fmt: skip
    out: dict[str, dict[str, float]] = {}
    for model, tokens_in, tokens_out, cost, steps in [*rows, *hosts]:
        entry = out.setdefault(provider_of(model), {"tokens": 0, "cost_usd": 0.0, "steps": 0})
        entry["tokens"] += int(tokens_in or 0) + int(tokens_out or 0)
        entry["cost_usd"] += float(cost or 0)
        entry["steps"] += int(steps or 0)
    return out


async def provider_limits(session: AsyncSession) -> dict[str, dict[str, float]]:
    """Soglie per provider: {slug: {monthly_usd?, monthly_tokens?}}. Spente se non impostate."""
    row = await session.get(AppSetting, PROVIDER_LIMITS_KEY)
    value = row.value if row and isinstance(row.value, dict) else {}
    return {k: dict(v) for k, v in value.items() if isinstance(v, dict)}


def provider_exceeded(
    slug: str, usage: dict[str, dict[str, float]], limits: dict[str, dict[str, float]]
) -> Exceeded | None:
    limit, used = limits.get(slug) or {}, usage.get(slug) or {}
    if limit.get("monthly_usd") and used.get("cost_usd", 0) >= limit["monthly_usd"]:
        return Exceeded("Provider", "costo", used.get("cost_usd", 0), limit["monthly_usd"])
    if limit.get("monthly_tokens") and used.get("tokens", 0) >= limit["monthly_tokens"]:
        return Exceeded("Provider", "token", used.get("tokens", 0), limit["monthly_tokens"])
    return None


async def provider_blocked(session: AsyncSession) -> dict[str, Exceeded]:
    """Provider oltre la loro soglia (vuoto senza soglie: nessun costo di calcolo)."""
    limits = await provider_limits(session)
    if not limits:
        return {}
    usage = await provider_usage(session)
    return {
        slug: exceeded
        for slug in limits
        if (exceeded := provider_exceeded(slug, usage, limits)) is not None
    }
