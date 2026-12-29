"""Quale modello riesce a scrivere codice, per tipo di lavoro, dai lavori del tavolo.

«Ha risposto» non è un successo. Per ogni compito di scrittura (agente che può modificare, non
una revisione) e per ogni modello che ci ha lavorato si guarda l'imbuto:

1. **ha scritto**: ha creato almeno una proposta di modifica;
2. **approvato**: la revisione di quel compito ha detto OK;
3. **applicato**: l'utente ha applicato almeno una sua proposta.

Un modello che non è proprio partito (quota, errore del servizio) è «non disponibile»: non dice
niente sulla sua bravura e resta fuori dal conto.

Accanto a «quante volte riesce» c'è «quanto costa riuscire»: tutto il tempo e la spesa del
modello su questi compiti, tentativi falliti compresi, divisi per i compiti approvati. A parità
di riuscita (entro `CLOSE`) è migliore chi ci mette meno.

Il tipo di lavoro è lo specialista adatto allo stack del progetto (WordPress, React…).
"""

import re
import uuid
from collections import defaultdict
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.specialists import for_stack
from app.db.models import EditProposal, Message, Team, TeamAgent, TeamRun, TeamTask, Workspace
from app.services.project import detected_stack
from app.services.writer_policy import base_name

# Sotto questo numero di compiti un tasso non dice ancora niente: nessun «migliore».
MIN_TASKS = 3
# Due tassi di riuscita più vicini di così si considerano pari: decide il tempo per successo.
CLOSE = 0.1
OTHER = "Altro"
PROPOSAL_RE = re.compile(r"^Proposta ([0-9a-f-]{36}) creata")
PASSED = ("verified", "approved")
FAILED = ("rejected", "contradicted")
SERVICE_ERROR = "errore del modello"


@dataclass
class Outcome:
    model: str
    remote: bool = False
    tasks: int = 0
    wrote: int = 0
    reviewed: int = 0
    approved: int = 0
    applied: int = 0
    unavailable: int = 0
    seconds: float = 0.0
    cost_usd: float = 0.0


def _is_review(task: TeamTask) -> bool:
    return task.verification is not None or any(a.get("review") for a in task.attempts or [])


def _verdict(task: TeamTask, run_tasks: list[TeamTask]) -> bool | None:
    """Cosa ha detto la prima revisione di questo compito (None: nessun esito)."""
    for other in run_tasks:
        if task.position in (other.depends_on or []) and _is_review(other):
            status = (other.verification or {}).get("status")
            return True if status in PASSED else False if status in FAILED else None
    return None


def _conversations(task: TeamTask) -> set[uuid.UUID]:
    """Le conversazioni di tutti i tentativi del compito."""
    ids = {task.conversation_id} if task.conversation_id else set()
    for attempt in task.attempts or []:
        if raw := attempt.get("conversation_id"):
            ids.add(uuid.UUID(str(raw)))
    return ids


async def _work_type(session: AsyncSession, workspace_id: uuid.UUID | None) -> str:
    workspace = await session.get(Workspace, workspace_id) if workspace_id else None
    if workspace is None:
        return OTHER
    stacks = await detected_stack(workspace)
    specialist = for_stack(stacks)
    return specialist.name if specialist else stacks[0] if stacks else OTHER


def _best_local(models: list[Outcome]) -> str | None:
    """Tra i locali con abbastanza compiti: il più riuscito e, tra quelli quasi pari, il più
    svelto ad arrivare a un'approvazione."""
    proven = [o for o in models if not o.remote and o.tasks >= MIN_TASKS and o.approved]
    if not proven:
        return None
    top = max(o.approved / o.tasks for o in proven)
    close = [o for o in proven if o.approved / o.tasks >= top - CLOSE]
    return min(close, key=lambda o: o.seconds / o.approved).model


def _out(o: Outcome) -> dict[str, Any]:
    per = o.approved or None
    return asdict(o) | {
        "seconds": round(o.seconds, 1),
        "cost_usd": round(o.cost_usd, 6),
        # None: nessun successo, quindi non c'è un «per successo».
        "seconds_per_success": round(o.seconds / per, 1) if per else None,
        "cost_per_success_usd": round(o.cost_usd / per, 6) if per else None,
    }


async def outcomes(
    session: AsyncSession,
    days: int,
    normalize: Callable[[str], str],
    is_remote: Callable[[str], bool],
    ignore_before: dict[str, datetime] | None = None,
) -> list[dict[str, Any]]:
    """Per tipo di lavoro (il più frequente prima): i modelli, dal più riuscito.
    `ignore_before`: per modello, i lavori fino a quel momento non contano."""
    since = datetime.now(UTC) - timedelta(days=days)
    rows = (
        await session.execute(
            select(TeamTask, Team.workspace_id, TeamRun.created_at)
            .join(TeamRun, TeamRun.id == TeamTask.run_id)
            .join(Team, Team.id == TeamRun.team_id)
            .where(TeamRun.created_at >= since, TeamRun.status != "running")
            .order_by(TeamTask.run_id, TeamTask.position)
        )
    ).all()
    by_run: dict[uuid.UUID, list[TeamTask]] = defaultdict(list)
    started: dict[uuid.UUID, datetime] = {}
    for task, _, created_at in rows:
        by_run[task.run_id].append(task)
        started[task.run_id] = created_at if created_at.tzinfo else created_at.replace(tzinfo=UTC)
    editors = set(await session.scalars(select(TeamAgent.id).where(TeamAgent.can_edit.is_(True))))
    writing = [
        (task, workspace_id)
        for task, workspace_id, _ in rows
        if task.status in ("done", "error") and task.agent_id in editors and not _is_review(task)
    ]
    conversation_ids = {c for task, _ in writing for c in _conversations(task)}
    messages: dict[uuid.UUID, list[Message]] = defaultdict(list)
    proposals: dict[str, str] = {}  # id della proposta → stato
    if conversation_ids:
        for m in await session.scalars(
            select(Message)
            .where(Message.conversation_id.in_(conversation_ids))
            .order_by(Message.created_at)
        ):
            messages[m.conversation_id].append(m)
        for p in await session.scalars(
            select(EditProposal).where(EditProposal.conversation_id.in_(conversation_ids))
        ):
            proposals[str(p.id)] = p.status

    types: dict[uuid.UUID | None, str] = {}
    table: dict[str, dict[str, Outcome]] = defaultdict(dict)
    totals: dict[str, int] = defaultdict(int)
    for task, workspace_id in writing:
        if workspace_id not in types:
            types[workspace_id] = await _work_type(session, workspace_id)
        work_type = types[workspace_id]
        # Chi ha lavorato e quali proposte ha creato: la proposta è del modello che ha parlato
        # per ultimo prima dell'esito dello strumento.
        written: dict[str, list[str]] = {}
        seconds: dict[str, float] = defaultdict(float)
        cost: dict[str, float] = defaultdict(float)
        for conversation_id in _conversations(task):
            speaker = None
            for m in messages.get(conversation_id, []):
                if m.role == "assistant" and m.model:
                    speaker = normalize(m.model)
                    written.setdefault(speaker, [])
                    seconds[speaker] += (m.duration_ms or 0) / 1000
                    cost[speaker] += m.cost_usd or 0
                elif m.role == "tool" and speaker and (found := PROPOSAL_RE.match(m.content)):
                    written[speaker].append(proposals.get(found[1], ""))
        unavailable = {
            normalize(str(e["from"]))
            for a in task.attempts or []
            for e in a.get("escalations") or []
            if e.get("from") and str(e.get("reason") or "").startswith(SERVICE_ERROR)
        } - set(written)
        if not written and not unavailable:
            continue
        totals[work_type] += 1
        verdict = _verdict(task, by_run[task.run_id])
        for model in {*written, *unavailable}:
            cutoff = (ignore_before or {}).get(base_name(model))
            if cutoff and started[task.run_id] <= cutoff:
                continue
            row = table[work_type].setdefault(model, Outcome(model, remote=is_remote(model)))
            if model in unavailable:
                row.unavailable += 1
                continue
            row.tasks += 1
            row.seconds += seconds[model]
            row.cost_usd += cost[model]
            if states := written[model]:
                row.wrote += 1
                row.reviewed += verdict is not None
                row.approved += verdict is True
                row.applied += "applied" in states

    def rank(o: Outcome) -> tuple[float, float, int]:
        return (o.approved / o.tasks if o.tasks else -1, o.wrote / o.tasks if o.tasks else -1,
                o.tasks)  # fmt: skip

    result = []
    for work_type in sorted(table, key=lambda t: -totals[t]):
        models = sorted(table[work_type].values(), key=rank, reverse=True)
        result.append({
            "work_type": work_type, "tasks": totals[work_type], "best_local": _best_local(models),
            "models": [_out(o) for o in models],
        })  # fmt: skip
    return result
