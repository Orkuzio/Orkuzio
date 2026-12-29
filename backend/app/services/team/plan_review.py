"""Piano da approvare: prima di far lavorare gli agenti l'utente vede il piano e lo approva,
lo fa rifare con un commento, corregge o toglie un compito, oppure lo scarta.

Il piano «planned» è quello della simulazione: compiti registrati, nessun agente partito."""

import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import TeamRun, TeamTask

MAX_REVISIONS = 5
INSTRUCTION_MAX = 4000


class PlanError(Exception):
    """Operazione non possibile sul piano (non è da approvare, compito sconosciuto…)."""


async def _planned(session: AsyncSession, team_id: uuid.UUID, run_id: uuid.UUID) -> TeamRun:
    run = await session.get(TeamRun, run_id)
    if run is None or run.team_id != team_id:
        raise PlanError("Richiesta non trovata")
    if run.status != "planned":
        raise PlanError("Non è un piano da approvare")
    return run


async def _tasks(session: AsyncSession, run_id: uuid.UUID) -> list[TeamTask]:
    return list(await session.scalars(
        select(TeamTask).where(TeamTask.run_id == run_id).order_by(TeamTask.position)
    ))  # fmt: skip


async def prepare_revision(
    session: AsyncSession, team_id: uuid.UUID, run_id: uuid.UUID, feedback: str
) -> None:
    """Il coordinatore rifà il piano con il commento dell'utente: il piano di prima e il
    commento restano nello stato (li legge la pianificazione), i compiti si tolgono."""
    run = await _planned(session, team_id, run_id)
    state = dict(run.state or {})
    revisions = list(state.get("plan_revisions") or [])
    if len(revisions) >= MAX_REVISIONS:
        raise PlanError(f"Al massimo {MAX_REVISIONS} revisioni del piano: approvalo o scartalo")
    rows = await _tasks(session, run_id)
    revisions.append({
        "plan": [{"agent": t.agent_name, "instruction": t.instruction,
                  "after": [d + 1 for d in t.depends_on or []]} for t in rows],
        "notes": run.plan_notes or "",
        "feedback": feedback.strip(),
    })  # fmt: skip
    for row in rows:
        await session.delete(row)
    state["plan_revisions"] = revisions
    state.pop("simulation", None)
    run.state = state
    run.status = "running"
    await session.commit()


def revision_text(revisions: list[dict[str, Any]]) -> str:
    """Per il coordinatore: i piani già proposti e cosa ne pensa l'utente (l'ultimo conta)."""
    lines = ["Hai già proposto un piano e l'utente ha chiesto di cambiarlo."]
    for number, revision in enumerate(revisions, 1):
        lines.append(f"\nPiano {number}:")
        for i, task in enumerate(revision.get("plan") or [], 1):
            after = f" (dopo {', '.join(map(str, task['after']))})" if task.get("after") else ""
            lines.append(f"{i}. {task['agent']}{after}: {task['instruction']}")
        lines.append(f"Commento dell'utente sul piano {number}: {revision.get('feedback')}")
    lines.append("\nFai un piano nuovo che segue il commento più recente; il resto della "
                 "richiesta non cambia.")  # fmt: skip
    return "\n".join(lines)


async def edit_task(
    session: AsyncSession, team_id: uuid.UUID, run_id: uuid.UUID, task_id: uuid.UUID,
    instruction: str,
) -> TeamRun:  # fmt: skip
    run = await _planned(session, team_id, run_id)
    row = await session.get(TeamTask, task_id)
    if row is None or row.run_id != run_id:
        raise PlanError("Compito non trovato")
    text = instruction.strip()[:INSTRUCTION_MAX]
    if not text:
        raise PlanError("L'istruzione non può essere vuota")
    row.instruction = text
    row.origin = ""
    state = dict(run.state or {})
    state["simulation"] = [
        {**t, "instruction": text} if t.get("task_id") == str(task_id) else t
        for t in state.get("simulation") or []
    ]
    state["plan_edited"] = True
    run.state = state
    await session.commit()
    return run


async def remove_task(
    session: AsyncSession, team_id: uuid.UUID, run_id: uuid.UUID, task_id: uuid.UUID
) -> TeamRun:
    """Toglie un compito: le posizioni si ricompattano, chi ne dipendeva eredita le sue
    dipendenze (l'ordine resta)."""
    run = await _planned(session, team_id, run_id)
    rows = await _tasks(session, run_id)
    removed = next((r for r in rows if r.id == task_id), None)
    if removed is None:
        raise PlanError("Compito non trovato")
    if len(rows) == 1:
        raise PlanError("È l'ultimo compito: scarta il piano invece di togliere il compito")
    gone = removed.position
    inherited = [d for d in removed.depends_on or [] if d != gone]

    def remap(depends: list[int]) -> list[int]:
        out: set[int] = set()
        for d in depends:
            if d == gone:
                out.update(inherited)
            else:
                out.add(d)
        return sorted(d - 1 if d > gone else d for d in out)

    await session.delete(removed)
    for row in rows:
        if row.id == task_id:
            continue
        row.depends_on = remap(list(row.depends_on or []))
        if row.position > gone:
            row.position -= 1
    state = dict(run.state or {})
    preview = [t for t in state.get("simulation") or [] if t.get("task_id") != str(task_id)]
    state["simulation"] = [{**t, "depends_on": remap(list(t.get("depends_on") or []))}
                           for t in preview]  # fmt: skip
    state["plan_edited"] = True
    run.state = state
    await session.commit()
    return run


async def discard(session: AsyncSession, team_id: uuid.UUID, run_id: uuid.UUID) -> None:
    run = await _planned(session, team_id, run_id)
    run.status = "stopped"
    run.error = "Piano scartato"
    await session.commit()
