"""Benchmark della modalità Auto dai dati reali (piano, evoluzione 7).

Per ogni risposta Auto degli ultimi `WINDOW_DAYS` giorni: il tipo di richiesta (semplice, media,
difficile, con gli stessi segnali usati per scegliere la partenza), il gradino da cui è partita,
se ha risposto lui o si è dovuti salire, e la velocità del gradino che ha risposto (token/s).

La proposta di ordine della scala tiene i modelli locali prima di quelli cloud (privacy e costi)
e, dentro ciascun gruppo, mette prima i gradini affidabili e veloci, poi quelli con pochi dati
(nell'ordine attuale), in fondo quelli che quasi sempre passano la mano. Si applica con un clic,
oppure da sola una volta alla settimana se l'opzione è attiva.
"""

import logging
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.auto import load_ladder, save_ladder
from app.agents.routing import route_score
from app.db.models import AppSetting, Message, utcnow

log = logging.getLogger(__name__)

WINDOW_DAYS = 30
MIN_SAMPLES = 5
RELIABLE = 0.6
UNRELIABLE = 0.3
SETTING_KEY = "auto_benchmark"
CATEGORIES = ("semplici", "medie", "difficili")


@dataclass
class Cell:
    starts: int = 0
    successes: int = 0
    answered: int = 0
    tokens: int = 0
    gen_ms: int = 0

    @property
    def rate(self) -> float | None:
        return round(self.successes / self.starts, 3) if self.starts else None

    @property
    def tok_s(self) -> float | None:
        return round(self.tokens / (self.gen_ms / 1000), 1) if self.gen_ms > 0 else None

    def out(self) -> dict[str, Any]:
        return asdict(self) | {"rate": self.rate, "tok_s": self.tok_s}


@dataclass
class Benchmark:
    turns: int = 0
    by_category: dict[str, dict[str, Cell]] = field(default_factory=dict)
    overall: dict[str, Cell] = field(default_factory=dict)


def category(text: str) -> str:
    return CATEGORIES[min(route_score(text), 2)]


async def collect(session: AsyncSession, days: int = WINDOW_DAYS) -> Benchmark:
    since = datetime.now(UTC) - timedelta(days=days)
    rows = list(
        await session.scalars(
            select(Message)
            .where(Message.created_at >= since, Message.role.in_(("user", "assistant")))
            .order_by(Message.conversation_id, Message.created_at)
            .limit(20_000)
        )
    )
    bench = Benchmark()
    last_user: dict[Any, str] = {}
    for m in rows:
        if m.role == "user":
            last_user[m.conversation_id] = m.content
            continue
        auto = (m.meta or {}).get("auto")
        if not isinstance(auto, dict) or not auto.get("start") or not auto.get("end"):
            continue
        start, end = str(auto["start"]), str(auto["end"])
        cat = category(last_user.get(m.conversation_id, ""))
        bench.turns += 1
        for table in (bench.by_category.setdefault(cat, {}), bench.overall):
            cell = table.setdefault(start, Cell())
            cell.starts += 1
            cell.successes += start == end
            answered = table.setdefault(end, Cell())
            answered.answered += 1
            if m.tokens_out and m.gen_ms:
                answered.tokens += m.tokens_out
                answered.gen_ms += m.gen_ms
    return bench


def propose(
    ladder: list[str], overall: dict[str, Cell], remote: set[str]
) -> tuple[list[str], dict[str, str]]:
    """(nuovo ordine, motivo per gradino). I gradini restano gli stessi: cambia solo l'ordine."""
    reasons: dict[str, str] = {}

    def rank(key: str) -> tuple[int, float, int]:
        cell = overall.get(key)
        base = key.split("+", 1)[0]
        speed_cell = overall.get(base) if cell is None or cell.tok_s is None else cell
        speed = (speed_cell.tok_s if speed_cell else None) or 0.0
        if cell is None or cell.starts < MIN_SAMPLES:
            reasons[key] = f"pochi dati ({cell.starts if cell else 0} partenze): resta dov'è"
            return (1, 0.0, ladder.index(key))
        rate = cell.rate or 0.0
        if rate < UNRELIABLE:
            reasons[key] = f"risponde da solo solo nel {rate:.0%} dei casi: in fondo al gruppo"
            return (2, 0.0, ladder.index(key))
        if rate >= RELIABLE:
            reasons[key] = f"affidabile ({rate:.0%}), {speed:g} token/s"
            return (0, -speed, ladder.index(key))
        reasons[key] = f"a metà ({rate:.0%}): resta dov'è"
        return (1, 0.0, ladder.index(key))

    local = [k for k in ladder if k.split("+", 1)[0] not in remote]
    cloud = [k for k in ladder if k.split("+", 1)[0] in remote]
    ordered = sorted(local, key=rank) + sorted(cloud, key=rank)
    for key in cloud:
        reasons[key] = reasons.get(key, "") + " · cloud: sempre dopo i locali"
    return ordered, reasons


async def report(session: AsyncSession, remote: set[str]) -> dict[str, Any]:
    bench = await collect(session)
    ladder = await load_ladder(session)
    proposal, reasons = propose(ladder, bench.overall, remote)
    setting = await session.get(AppSetting, SETTING_KEY)
    state = dict(setting.value) if setting and isinstance(setting.value, dict) else {}
    return {
        "window_days": WINDOW_DAYS,
        "turns": bench.turns,
        "categories": {c: {k: v.out() for k, v in t.items()} for c, t in bench.by_category.items()},
        "overall": {k: v.out() for k, v in bench.overall.items()},
        "ladder": ladder,
        "proposal": proposal,
        "reasons": reasons,
        "changed": proposal != ladder,
        "auto_apply": bool(state.get("auto_apply")),
        "applied_at": state.get("applied_at"),
    }


async def set_state(session: AsyncSession, **changes: Any) -> None:
    setting = await session.get(AppSetting, SETTING_KEY)
    value = dict(setting.value) if setting and isinstance(setting.value, dict) else {}
    value.update(changes)
    if setting is None:
        session.add(AppSetting(key=SETTING_KEY, value=value))
    else:
        setting.value = value
    await session.commit()


async def apply(session: AsyncSession, remote: set[str]) -> list[str]:
    bench = await collect(session)
    ladder = await load_ladder(session)
    proposal, _ = propose(ladder, bench.overall, remote)
    if proposal != ladder:
        await save_ladder(session, proposal)
        log.info("Scala Auto riordinata dai dati: %s", proposal)
    await set_state(session, applied_at=utcnow().isoformat())
    return proposal
