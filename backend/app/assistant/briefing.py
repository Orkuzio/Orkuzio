"""Il briefing: cosa merita attenzione oggi, ricavato dai dati (nessun modello coinvolto)."""

import uuid
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import (
    EditProposal,
    Fact,
    Job,
    Routine,
    Task,
    Team,
    TeamRun,
    TeamTask,
    ToolReceipt,
    Workspace,
    utcnow,
)

RECENT = timedelta(days=14)
STALE_PROPOSAL = timedelta(hours=24)
STALE_TASK = timedelta(days=7)
DECISIONS = timedelta(days=7)
PRIORITY = {"alta": 0, "media": 1, "bassa": 2, "info": 3}


@dataclass
class Item:
    kind: str
    priority: str  # alta | media | bassa | info
    title: str
    detail: str = ""
    link: str = ""
    # Azione proposta (parte solo con un clic): {"kind": "resume_run" | "dismiss_run",
    # "team_id", "run_id"}. Un lavoro ripreso si può anche ignorare.
    action: dict[str, str] | None = None


@dataclass
class Briefing:
    generated_at: str
    items: list[Item] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        items = sorted(self.items, key=lambda i: PRIORITY[i.priority])
        counts = {p: sum(i.priority == p for i in items) for p in PRIORITY}
        return {"generated_at": self.generated_at, "counts": counts,
                "items": [asdict(i) for i in items]}  # fmt: skip


def _aware(value: datetime) -> datetime:
    from datetime import UTC

    return value if value.tzinfo else value.replace(tzinfo=UTC)


async def build(session: AsyncSession, now: datetime | None = None) -> Briefing:
    now = now or utcnow()
    briefing = Briefing(now.isoformat())
    add = briefing.items.append
    teams = {t.id: t.name for t in await session.scalars(select(Team))}
    workspaces = {w.id: w.name for w in await session.scalars(select(Workspace))}

    # Lavori del tavolo incompleti: fermati o in errore con compiti non riusciti.
    runs = list(await session.scalars(
        select(TeamRun)
        .where(TeamRun.status.in_(("stopped", "error", "planned", "done")),
               TeamRun.created_at >= now - RECENT)
        .order_by(TeamRun.created_at.desc())
    ))  # fmt: skip
    for run in runs:
        if (run.state or {}).get("dismissed"):
            continue
        link = f"/team?team={run.team_id}&run={run.id}"
        team = teams.get(run.team_id, "tavolo")
        if run.status == "planned":
            add(Item("planned_run", "bassa", f"Piano simulato mai eseguito · {team}",
                     run.request[:160], link))  # fmt: skip
            continue
        unfinished = await session.scalar(
            select(func.count()).select_from(TeamTask)
            .where(TeamTask.run_id == run.id, TeamTask.status != "done")
        )  # fmt: skip
        if not unfinished:
            continue
        state_label = {"stopped": "fermato", "error": "in errore"}.get(
            run.status, "finito con compiti non riusciti"
        )
        failures = (
            "1 compito non riuscito" if unfinished == 1 else f"{unfinished} compiti non riusciti"
        )
        add(Item(
            "incomplete_run", "media", f"Lavoro {state_label} · {team}",
            f"{run.request[:160]} — {failures}"
            + (f" ({run.error[:120]})" if run.error else ""),
            link, {"kind": "resume_run", "team_id": str(run.team_id), "run_id": str(run.id)},
        ))  # fmt: skip

    # Risultati non verificati negli ultimi giorni.
    for run in await session.scalars(
        select(TeamRun).where(TeamRun.status == "done", TeamRun.created_at >= now - RECENT)
    ):
        if (run.state or {}).get("dismissed"):
            continue
        checked = (run.state or {}).get("verification") or {}
        if checked.get("status") in ("contradicted", "approved"):
            add(Item(
                "unverified", "alta" if checked["status"] == "contradicted" else "bassa",
                f"Risultato {checked.get('label', 'non verificato')} · "
                f"{teams.get(run.team_id, 'tavolo')}",
                run.request[:160] + (f" — {'; '.join(checked.get('evidence', [])[:2])}"
                                     if checked.get("evidence") else ""),
                f"/team?team={run.team_id}&run={run.id}",
                {"kind": "dismiss_run", "team_id": str(run.team_id), "run_id": str(run.id)},
            ))  # fmt: skip

    # Azioni esterne con esito incerto.
    uncertain = await session.scalar(
        select(func.count()).select_from(ToolReceipt).where(ToolReceipt.status == "uncertain")
    )
    if uncertain:
        add(Item("uncertain_actions", "alta", f"{uncertain} azioni esterne con esito incerto",
                 "Partite senza risposta: dì com'è andata prima che il lavoro riparta.",
                 "/activity"))  # fmt: skip

    # Modifiche proposte in attesa da più di un giorno.
    old = list(await session.scalars(
        select(EditProposal)
        .where(EditProposal.status == "pending", EditProposal.created_at <= now - STALE_PROPOSAL)
        .order_by(EditProposal.created_at)
    ))  # fmt: skip
    if old:
        paths = sorted({p.path for p in old})
        add(Item("stale_proposals", "media", f"{len(old)} modifiche in attesa da più di un giorno",
                 ", ".join(paths[:5]) + (" …" if len(paths) > 5 else ""), "/activity"))  # fmt: skip

    # Routine e lavori in background falliti.
    for routine in await session.scalars(
        select(Routine).where(Routine.enabled.is_(True), Routine.last_status == "error")
    ):
        add(Item("routine_error", "alta", f"La routine «{routine.name}» è fallita",
                 routine.last_error[:200], "/routines"))  # fmt: skip
    failed = await session.scalar(
        select(func.count()).select_from(Job)
        .where(Job.status == "failed", Job.finished_at >= now - timedelta(days=2))
    )  # fmt: skip
    if failed:
        add(Item("failed_jobs", "media", f"{failed} lavori in background falliti (ultimi 2 giorni)",
                 "Indice, memoria o routine: il dettaglio è nel Monitor.", "/monitor"))  # fmt: skip

    # Attività aperte ferme da più di una settimana, per workspace.
    stale: dict[uuid.UUID | None, list[Task]] = {}
    for task in await session.scalars(
        select(Task)
        .where(Task.status == "open", Task.created_at <= now - STALE_TASK)
        .order_by(Task.created_at)
    ):
        stale.setdefault(task.workspace_id, []).append(task)
    for workspace_id, tasks in stale.items():
        where = workspaces.get(workspace_id, "senza workspace") if workspace_id else "generali"
        add(Item(
            "stale_tasks", "bassa", f"{len(tasks)} attività aperte da più di 7 giorni · {where}",
            "Le più vecchie: " + "; ".join(t.title[:60] for t in tasks[:3]),
        ))  # fmt: skip

    # Decisioni: da rivedere (data o condizione arrivata) e prese di recente.
    today = now.astimezone().date()  # data locale
    for fact in await session.scalars(
        select(Fact).where(Fact.kind == "decision", Fact.status == "active")
    ):
        details = fact.details or {}
        revisit_on = details.get("revisit_on")
        due = False
        if isinstance(revisit_on, str):
            try:
                due = date.fromisoformat(revisit_on) <= today
            except ValueError:
                due = False
        if details.get("state") == "revisit" or due:
            add(Item("decision_revisit", "media", f"Decisione da rivedere: {fact.content[:120]}",
                     str(details.get("revisit") or details.get("rationale") or "")[:200],
                     "/memory"))  # fmt: skip
        elif _aware(fact.created_at) >= now - DECISIONS:
            add(Item("decision_recent", "info", f"Decisione recente: {fact.content[:120]}",
                     str(details.get("rationale") or "")[:200], "/memory"))  # fmt: skip
    return briefing


def to_markdown(data: dict[str, Any]) -> str:
    """Il briefing come messaggio di chat."""
    items = data.get("items") or []
    if not items:
        return "**Briefing dell'assistente**\n\nNiente che richieda attenzione oggi."
    labels = {"alta": "🔴 Priorità alta", "media": "🟠 Da guardare", "bassa": "🟡 Quando puoi",
              "info": "ℹ️ Da ricordare"}  # fmt: skip
    lines = ["**Briefing dell'assistente**"]
    for priority, label in labels.items():
        chosen = [i for i in items if i["priority"] == priority]
        if not chosen:
            continue
        lines.append(f"\n**{label}**")
        for i in chosen:
            title = f"[{i['title']}]({i['link']})" if i.get("link") else i["title"]
            lines.append(f"- {title}" + (f" — {i['detail']}" if i.get("detail") else ""))
    lines.append("\nNiente viene fatto da solo: le azioni partono dall'Attività, con un clic.")
    return "\n".join(lines)
