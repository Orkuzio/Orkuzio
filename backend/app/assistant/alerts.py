"""«Da fare ora», in cima alla Dashboard: le azioni che aspettano l'utente, la più urgente prima.

Ogni voce è scritta come una cosa da fare. Parte dal briefing (richieste al tavolo interrotte,
risultati contraddetti, azioni incerte, decisioni da rivedere), raggruppato per non ripetere la
stessa riga, e aggiunge attività urgenti, richieste ferme, modifiche da approvare, ricordi da
rivedere e i modelli che passano di rado la revisione. Nessun modello coinvolto.
"""

import uuid
from collections import Counter
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import UTC, date, datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.assistant import briefing
from app.db.models import EditProposal, Fact, Task, TeamRun, utcnow
from app.services import task_order, writer_policy
from app.services.chat.prompts import make_title
from app.services.model_outcomes import outcomes

OUTCOME_DAYS = 30
# Si propone di togliere un modello solo quando i numeri sono netti: abbastanza revisioni e
# quasi tutte bocciate.
MIN_REVIEWS = 5
FAILING = 0.8
MAX_TASKS = 3
FROM_BRIEFING = ("unverified", "incomplete_run", "uncertain_actions", "decision_revisit")
# A parità di livello, l'ordine in cui conviene occuparsene.
ORDER = (
    "task",
    "unverified",
    "uncertain_actions",
    "stuck_run",
    "proposals",
    "incomplete_run",
    "decision_revisit",
    "memories",
    "model",
)
STUCK = {
    "consent": "Aspetta la tua risposta sul cloud",
    "queued": "Routine interrotta, in attesa della coda",
}


@dataclass
class Alert:
    kind: str  # uno di ORDER
    level: str  # alta | media
    title: str
    detail: str
    href: str
    # Le poche parole della card principale; `detail` è per intero, dietro il clic.
    short: str = ""
    # Solo per kind "model": il modello su cui l'avviso propone di decidere.
    model: str | None = None
    # I lavori del tavolo dietro l'avviso, dal più recente: {"team_id", "run_id"}.
    runs: list[dict[str, str]] = field(default_factory=list)
    # Solo per kind "task": l'attività, da segnare come fatta.
    task_id: str | None = None


def _plain(model: str) -> str:
    """Il nome del modello senza il prefisso del servizio («@ollama/»)."""
    return model.split("/", 1)[-1] if model.startswith("@") else model


def _team(item: briefing.Item) -> str:
    """Il tavolo di una voce del briefing: sta in coda al titolo."""
    return item.title.rsplit(" · ", 1)[-1]


async def _waiting(session: AsyncSession, now: datetime) -> list[Alert]:
    count, oldest = (
        await session.execute(
            select(func.count(), func.min(EditProposal.created_at)).where(
                EditProposal.status == "pending"
            )
        )
    ).one()
    if not count or oldest is None:
        return []
    days = (now - (oldest if oldest.tzinfo else oldest.replace(tzinfo=UTC))).days
    since = "" if days < 1 else f"In attesa da {'un giorno' if days == 1 else f'{days} giorni'}. "
    title = "Approva una modifica" if count == 1 else f"Approva {count} modifiche"
    detail = f"{since}Finché non decidi, i file restano come prima."
    return [Alert("proposals", "media", title, detail, "/activity", short=since.rstrip(". "))]


async def _memories(session: AsyncSession) -> list[Alert]:
    found = dict(
        (
            await session.execute(
                select(Fact.status, func.count())
                .where(Fact.review != "", Fact.status.in_(("active", "pending")))
                .group_by(Fact.status)
            )
        ).all()
    )
    count = sum(found.values())
    if not count:
        return []
    pending = found.get("pending", 0)
    detail = (
        f"{pending} da confermare prima che vengano usati."
        if pending
        else "Cose che il sistema ricorda e che forse sono cambiate."
    )
    title = "Rivedi un ricordo" if count == 1 else f"Rivedi {count} ricordi"
    return [Alert("memories", "media", title, detail, "/memory", short=detail.rstrip("."))]


def _stuck(runs: list[dict[str, str | None]]) -> list[Alert]:
    """Richieste «in corso» che in realtà non avanzano: aspettano l'utente."""
    return [
        Alert(
            "stuck_run", "alta", f"Sblocca la richiesta ferma · {run['team']}",
            f"{STUCK.get(run['phase'] or '', 'Non è in esecuzione')}: {run['request']}",
            str(run["href"]),
            short=STUCK.get(run["phase"] or "", "Non è in esecuzione"),
        )
        for run in runs
    ]  # fmt: skip


async def _failing_models(
    session: AsyncSession, normalize: Callable[[str], str], is_remote: Callable[[str], bool]
) -> list[Alert]:
    reviewed: Counter[str] = Counter()
    approved: Counter[str] = Counter()
    best: set[str] = set()
    policy = await writer_policy.load(session)
    for work_type in await outcomes(session, OUTCOME_DAYS, normalize, is_remote, policy.kept):
        if work_type["best_local"]:
            best.add(writer_policy.base_name(work_type["best_local"]))
        for row in work_type["models"]:
            name = writer_policy.base_name(row["model"])
            reviewed[name] += row["reviewed"]
            approved[name] += row["approved"]
    # Il miglior locale non si propone di toglierlo, e chi è già escluso non fa più notizia.
    skip = best | set(policy.excluded)
    failing = sorted(
        (
            ((total - approved[model]) / total, total, model)
            for model, total in reviewed.items()
            if model not in skip
            and total >= MIN_REVIEWS
            and (total - approved[model]) / total >= FAILING
        ),
        reverse=True,
    )
    return [
        Alert(
            "model", "media", f"Togli {_plain(model)} dalla scrittura del codice",
            f"Non passa il {round(rate * 100)}% delle revisioni: {total - approved[model]} "
            f"bocciature su {total} negli ultimi {OUTCOME_DAYS} giorni.",
            "/monitor",
            model=model,
            short=f"Non passa il {round(rate * 100)}% delle revisioni",
        )
        for rate, total, model in failing[:2]
    ]  # fmt: skip


async def _urgent_tasks(session: AsyncSession, today: date) -> list[Alert]:
    """Le attività da fare subito: critiche, scadute o in scadenza oggi."""
    found = await session.scalars(select(Task).where(Task.status == "open"))
    urgent = [t for t in task_order.in_order(list(found), today) if not task_order.level(t, today)]
    out = []
    for task in urgent[:MAX_TASKS]:
        why = task_order.due_label(task, today)
        if task.priority == "critical":
            why = f"critica, {why}" if why else "critica"
        out.append(
            Alert(
                "task", "alta", task.title, f"Attività {why}.", "/",
                short=f"Attività {why}", task_id=str(task.id),
            )
        )  # fmt: skip
    return out


async def _from_briefing(session: AsyncSession, now: datetime) -> list[Alert]:
    # Una riga per problema e per tavolo: la più recente, con il conteggio. I lavori a metà
    # stanno insieme comunque siano finiti (fermati, in errore, compiti non riusciti).
    groups: dict[str, list[briefing.Item]] = {}
    for item in (await briefing.build(session, now)).items:
        if item.kind not in FROM_BRIEFING or item.priority not in ("alta", "media"):
            continue
        if item.kind in ("incomplete_run", "unverified"):
            key = f"{item.kind} {_team(item)}"
        elif item.kind == "decision_revisit":
            key = f"{item.title}{item.detail}"
        else:
            key = item.title
        groups.setdefault(key, []).append(item)
    out = []
    for items in groups.values():
        first = items[0]
        count = len(items)
        team = _team(first)
        detail = first.detail
        if first.kind == "incomplete_run":
            what = "una richiesta interrotta" if count == 1 else f"{count} richieste interrotte"
            title = f"Riprendi {what} · {team}"
            latest = "" if count == 1 else "L'ultima: "
            detail = f"Richieste al team fermate o con compiti falliti. {latest}{detail}"
        elif first.kind == "unverified":
            what = "il risultato smentito" if count == 1 else f"{count} risultati smentiti"
            title = f"Correggi {what} dalle prove · {team}"
        elif first.kind == "uncertain_actions":
            title, detail = "Conferma l'esito delle azioni esterne", f"{first.title}. {detail}"
        else:
            title = first.title.replace("Decisione da rivedere:", "Rivedi la decisione:")
        if count > 1 and first.kind != "incomplete_run":
            others = "un altro simile" if count == 2 else f"altri {count - 1} simili"
            detail = f"Più {others}. Il più recente: {detail}"
        runs = [
            {"team_id": i.action["team_id"], "run_id": i.action["run_id"]}
            for i in items
            if i.action
        ]
        short = ""
        if runs:  # il più recente: il suo titolo breve basta a riconoscerlo
            latest_run = await session.get(TeamRun, uuid.UUID(runs[0]["run_id"]))
            if latest_run is not None:
                short = (latest_run.state or {}).get("title") or make_title(latest_run.request)
        elif first.kind == "uncertain_actions":
            short = first.title
        out.append(
            Alert(first.kind, first.priority, title, detail, first.link, short=short, runs=runs)
        )
    return out


async def build(
    session: AsyncSession,
    normalize: Callable[[str], str],
    is_remote: Callable[[str], bool],
    stuck: list[dict[str, str | None]] | None = None,
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    """Le cose da fare, le più urgenti prima."""
    now = now or utcnow()
    alerts = [
        *await _urgent_tasks(session, now.astimezone().date()),
        *_stuck(stuck or []),
        *await _from_briefing(session, now),
        *await _waiting(session, now),
        *await _memories(session),
        *await _failing_models(session, normalize, is_remote),
    ]
    alerts.sort(key=lambda a: (a.level != "alta", ORDER.index(a.kind)))
    return [asdict(a) for a in alerts]
