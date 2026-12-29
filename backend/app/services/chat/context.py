"""Contesto dal progetto, dalle conversazioni passate, dalla memoria e dalle attività."""

import logging
import uuid
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select

from app.agents.auto import (
    Rung,
)
from app.agents.routing import (
    CHARS_PER_TOKEN,
)
from app.db.models import (
    Workspace,
)
from app.indexer.service import format_hits, get_indexer
from app.memory.service import get_memory

log = logging.getLogger(__name__)


PROJECT_CONTEXT_CHARS = 9_000
PROJECT_CONTEXT_SHARE = 0.25
PAST_TURNS = 2
PAST_TURN_MIN_SCORE = 0.6
PAST_TURN_CHARS = 1_200


@dataclass
class Section:
    """Una parte del contesto: nome (per il piano), testo e fonti (id, mai i testi)."""

    name: str
    text: str
    sources: dict[str, Any] = field(default_factory=dict)


async def gather_sections(
    workspace: Workspace | None,
    conversation_id: uuid.UUID,
    query: str,
    rung: Rung,
    wanted: frozenset[str],
) -> list[Section]:
    """Le sezioni di memoria richieste dal piano (`facts`, `index`, `conversations`, `tasks`),
    ciascuna con le sue fonti. Rispettano le impostazioni dell'indice e l'isolamento tra
    workspace; se l'indice non è disponibile non aggiungono nulla."""
    indexer = get_indexer()
    if indexer is None or not query.strip():
        return []
    try:
        settings = await indexer.settings()
    except Exception:  # noqa: BLE001
        return []
    out: list[Section] = []
    if "facts" in wanted and (memory := get_memory()) is not None and settings.long_term_memory:
        try:
            block, facts = await long_term_context(memory, workspace, query)
        except Exception as exc:  # noqa: BLE001
            log.info("Memoria a lungo termine non disponibile: %s", exc)
            block, facts = "", []
        if block:
            out.append(Section("facts", block, {"facts": facts}))
    if "index" in wanted and workspace is not None and settings.project_context:
        budget = PROJECT_CONTEXT_CHARS
        if rung.context:
            budget = min(budget, int(rung.context * CHARS_PER_TOKEN * PROJECT_CONTEXT_SHARE))
        try:
            hits = await indexer.search(workspace.id, query, 8)
        except Exception as exc:  # noqa: BLE001 — Qdrant o embedding non raggiungibili
            log.info("Contesto del progetto non disponibile: %s", exc)
            hits = []
        text = format_hits(hits, budget)
        if text:
            used = [h for h in hits if f"--- {h.path}:{h.start_line}-{h.end_line}" in text]
            out.append(Section(
                "index",
                "Parti del progetto probabilmente pertinenti, trovate dall'indice (possono "
                "essere incomplete o non aggiornate: rileggi i file con read_file prima di "
                "proporre modifiche, e cita file e righe quando rispondi):\n" + text,
                {"files": [{"path": h.path, "start": h.start_line, "end": h.end_line,
                            "symbol": h.symbol} for h in used]},
            ))  # fmt: skip
    if "conversations" in wanted and settings.conversation_memory:
        try:
            turns = await indexer.search_turns(
                query, workspace_id=workspace.id if workspace else None,
                exclude_conversation=conversation_id, k=PAST_TURNS,
                min_score=PAST_TURN_MIN_SCORE,
            )  # fmt: skip
        except Exception as exc:  # noqa: BLE001
            log.info("Memoria delle conversazioni non disponibile: %s", exc)
            turns = []
        if turns:
            lines = [
                f"--- «{t.title}»\nDomanda: {t.question[:300]}\n"
                f"Risposta: {t.answer[:PAST_TURN_CHARS]}"
                for t in turns
            ]
            out.append(Section(
                "conversations",
                "Dalle conversazioni passate con l'utente (usale se la domanda si riferisce a "
                "qualcosa di già discusso, altrimenti ignorale):\n" + "\n".join(lines),
                {"conversations": [{"id": t.conversation_id, "title": t.title,
                                    "score": t.score} for t in turns]},
            ))  # fmt: skip
    if "tasks" in wanted:
        try:
            tasks_block, open_tasks = await open_tasks_context(workspace)
        except Exception as exc:  # noqa: BLE001
            log.info("Attività non disponibili: %s", exc)
            tasks_block, open_tasks = "", []
        if tasks_block:
            out.append(Section("tasks", tasks_block, {"tasks": open_tasks}))
    return out


LONG_TERM_FACTS = 6
PLANNING_KINDS = ("decision", "project")  # ricordi che servono a dividere il lavoro
OPEN_TASKS = 10


async def open_tasks_context(workspace: Workspace | None) -> tuple[str, list[dict[str, Any]]]:
    """Attività ancora aperte del workspace (e quelle generali): il lavoro in sospeso resta
    visibile anche in una conversazione nuova."""
    from app.db.models import Task
    from app.db.session import get_sessionmaker
    from app.services import task_order

    indexer = get_indexer()
    maker = indexer.sessionmaker if indexer is not None else get_sessionmaker()
    async with maker() as session:
        scope = (
            (Task.workspace_id == workspace.id) | Task.workspace_id.is_(None)
            if workspace
            else Task.workspace_id.is_(None)
        )
        found = await session.scalars(select(Task).where(Task.status == "open", scope))
        rows = task_order.in_order(list(found))[:OPEN_TASKS]
    if not rows:
        return "", []
    lines = [
        f"- {task_order.tag(t)}{t.title}" + (f" ({t.detail[:160]})" if t.detail else "")
        for t in rows
    ]
    block = (
        "Attività ancora aperte, la più urgente per prima (se la richiesta ne completa una, "
        "dillo; gli agenti possono segnarla con complete_task):\n" + "\n".join(lines)
    )
    return block, [{"id": str(t.id), "title": t.title} for t in rows]


def fact_line(f: Any) -> str:
    """Un ricordo nel contesto; le decisioni portano con sé perché e alternative scartate."""
    line = f"- [{f.kind}] {f.subject + ': ' if f.subject else ''}{f.content}"
    details = getattr(f, "details", None) or {}
    if f.kind == "decision" and details:
        if details.get("rationale"):
            line += f" — perché: {details['rationale']}"
        if details.get("alternatives"):
            line += f" — scartate: {', '.join(details['alternatives'])}"
        if details.get("state") == "revisit":
            line += " — DA RIVALUTARE"
        elif details.get("revisit"):
            line += f" — da rivedere se: {details['revisit']}"
    return line


async def recorded_decisions(workspace: Workspace | None, query: str) -> str:
    """Decisioni e fatti di progetto pertinenti alla richiesta, per chi pianifica: senza, il
    coordinatore inventava regole e codici in contrasto con quelli già decisi (visto dal vivo)."""
    indexer, memory = get_indexer(), get_memory()
    if indexer is None or memory is None or workspace is None or not query.strip():
        return ""
    try:
        if not (await indexer.settings()).long_term_memory:
            return ""
        pinned = await memory.profile(workspace.id)
        recalled = [r.fact for r in await memory.recall(query, workspace.id, LONG_TERM_FACTS)]
    except Exception as exc:  # noqa: BLE001 — Qdrant o embedding non raggiungibili
        log.info("Decisioni registrate non disponibili: %s", exc)
        return ""
    facts = {f.id: f for f in [*pinned, *recalled] if f.kind in PLANNING_KINDS}
    return "\n".join(fact_line(f) for f in facts.values())


async def long_term_context(
    memory: Any, workspace: Workspace | None, query: str
) -> tuple[str, list[dict[str, Any]]]:
    """Profilo dell'utente (sempre) + ricordi pertinenti alla domanda + i loro collegamenti."""
    workspace_id = workspace.id if workspace else None
    profile = await memory.profile(workspace_id)
    recalled = await memory.recall(query, workspace_id, LONG_TERM_FACTS)
    seen = {f.id for f in profile}
    facts = [*profile, *(r.fact for r in recalled if r.fact.id not in seen)]
    if not facts:
        return "", []
    await memory.mark_used([f.id for f in facts])
    lines = [fact_line(f) for f in facts]
    links = await memory.graph_lines([r.fact.id for r in recalled])
    if links:
        lines.append("Collegamenti noti: " + "; ".join(f"{g.source} —{g.kind}→ {g.target}"
                                                       for g in links))  # fmt: skip
    block = (
        "Cosa sai dell'utente e dei suoi progetti (memoria a lungo termine: usala quando serve, "
        "ma quello che l'utente dice ora ha la precedenza; se ricordi qualcosa, dillo citando "
        "progetto, file e soluzione):\n" + "\n".join(lines)
    )
    return block, [{"id": str(f.id), "kind": f.kind, "content": f.content} for f in facts]
