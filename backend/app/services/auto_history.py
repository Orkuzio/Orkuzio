"""Storia della modalità Auto letta dal database: turni conclusi e token cloud di oggi.

Ogni risposta finale in Auto salva in `Message.meta["auto"]` il gradino di partenza e quello
che ha risposto. Da qui si ricavano la memoria per conversazione e le statistiche per gradino.
"""

from collections.abc import Iterable
from datetime import UTC, datetime, time, timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.routing import AutoTurn
from app.db.models import HostUsage, Message

STATS_WINDOW_DAYS = 30
STATS_LIMIT = 1_000


def turns_from(messages: Iterable[Message]) -> list[AutoTurn]:
    """Turni Auto di questi messaggi, dal più recente."""
    turns = []
    for m in messages:
        auto = (m.meta or {}).get("auto") if m.role == "assistant" else None
        if isinstance(auto, dict) and auto.get("start") and auto.get("end"):
            turns.append(AutoTurn(str(auto["start"]), str(auto["end"])))
    return list(reversed(turns))


async def recent_turns(session: AsyncSession) -> list[AutoTurn]:
    since = datetime.now(UTC) - timedelta(days=STATS_WINDOW_DAYS)
    rows = await session.scalars(
        select(Message)
        .where(Message.role == "assistant", Message.meta.is_not(None), Message.created_at >= since)
        .order_by(Message.created_at.desc())
        .limit(STATS_LIMIT)
    )
    # rows arriva dal più recente: turns_from vuole l'ordine cronologico.
    return turns_from(list(rows)[::-1])


def month_start() -> datetime:
    today = datetime.now(UTC).date()
    return datetime(today.year, today.month, 1, tzinfo=UTC)


def _day_start() -> datetime:
    return datetime.combine(datetime.now(UTC).date(), time.min, tzinfo=UTC)


async def spent_since(session: AsyncSession, start: datetime) -> float:
    total = await session.scalar(
        select(func.sum(Message.cost_usd)).where(Message.created_at >= start)
    )
    # Anche ciò che gli altri computer collegati spendono con i modelli cloud di questo.
    hosts = await session.scalar(
        select(func.sum(HostUsage.cost_usd)).where(HostUsage.created_at >= start)
    )
    return float(total or 0) + float(hosts or 0)


async def spent_this_month(session: AsyncSession) -> float:
    return await spent_since(session, month_start())


async def spent_today(session: AsyncSession) -> float:
    return await spent_since(session, _day_start())


async def paid_models(session: AsyncSession) -> set[str]:
    """Modelli che questo mese sono costati qualcosa (anche senza un prezzo impostato, come
    Claude Code che dichiara il costo da sé)."""
    rows = await session.scalars(
        select(Message.model).where(Message.created_at >= month_start(), Message.cost_usd > 0)
    )
    return {m for m in rows if m}


async def cloud_tokens_today(session: AsyncSession, remote_models: set[str]) -> int:
    """Token (in + out) usati oggi con modelli remoti, in chat e al tavolo."""
    if not remote_models:
        return 0
    start = datetime.combine(datetime.now(UTC).date(), time.min, tzinfo=UTC)
    rows = await session.execute(
        select(Message.tokens_in, Message.tokens_out).where(
            Message.role == "assistant",
            Message.created_at >= start,
            Message.model.in_(remote_models),
        )
    )
    return sum((a or 0) + (b or 0) for a, b in rows)
