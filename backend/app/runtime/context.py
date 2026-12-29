"""Le istruzioni di sistema e gli strumenti di un agente, costruiti allo stesso modo ovunque.

**Piano del contesto (Q2).** Prima le istruzioni, che non si tagliano mai: intestazione
(chi è l'agente nel tavolo), istruzioni del workspace o di base, note della modalità, servizi
collegati, lingua. Poi le sezioni, in ordine di priorità, dentro un budget proporzionato alla
finestra del modello (`CONTEXT_SHARE`). Si tagliano dal fondo:

1. `specialist`: identità, note curate e skill;
2. `project`: convenzioni e documenti del progetto;
3. `readme`: il README del progetto, cioè le sue regole (al massimo un terzo del budget);
4. `facts`: memoria a lungo termine (profilo e ricordi pertinenti, isolati per workspace);
5. `index`: pezzi del progetto trovati dall'indice;
6. `conversations`: conversazioni passate simili;
7. `tasks`: attività aperte.

Il sistema è uno solo; ogni modalità accende le sue sezioni (`MODE_SECTIONS`): la chat tutte, il
tavolo niente conversazioni passate (Q2-a) né README (lo riceve chi pianifica), indice e attività
solo su richiesta con gli strumenti.
Compito e risultati dei colleghi (con la consegna) sono nel messaggio dell'agente, non qui.

Privacy: un workspace solo locale non manda memoria a un modello remoto. Le fonti usate (id dei
ricordi, file, conversazioni, attività) e l'esito di ogni sezione (inclusa, tagliata, esclusa)
tornano in `AgentContext.memory`: la chat le salva sulla risposta, il tavolo anche sul tentativo.
`agent_system` è la versione per gli agenti CLI (Claude Code, Copilot).
"""

import asyncio
import uuid
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.auto import Rung
from app.agents.language import language_instruction
from app.agents.routing import CHARS_PER_TOKEN
from app.agents.specialists import SpecialistInfo, select_skills
from app.db.models import Workspace
from app.orchestration.code_context import README_CHARS, readme_context
from app.services.chat.prompts import agent_system_prompt, base_system_prompt, system_prompt
from app.tools.base import Tool
from app.workspace import files

PLAN = ("specialist", "project", "readme", "facts", "index", "conversations", "tasks")
MEMORY_SECTIONS = frozenset({"readme", "facts", "index", "conversations", "tasks"})
MODE_SECTIONS: dict[str, frozenset[str]] = {
    "chat": frozenset(PLAN),
    "team": frozenset({"specialist", "project", "facts"}),
}
# Quota della finestra del modello per le sezioni (le istruzioni e la conversazione stanno fuori);
# senza finestra dichiarata, un tetto fisso.
CONTEXT_SHARE = 0.35
DEFAULT_CONTEXT_CHARS = 24_000
MIN_TRUNCATED_CHARS = 600
README_HEAD = (
    "Dal README del progetto (dice come deve comportarsi: se il codice fa altro, di solito sbaglia "
    "il codice; quello che chiede l'utente ha la precedenza):\n"
)


@dataclass(frozen=True)
class MemoryQuery:
    """Le sezioni di memoria per questa conversazione: su cosa cercare e con quale modello."""

    conversation_id: uuid.UUID
    query: str
    rung: Rung
    mode: str = "chat"


def budget_chars(rung: Rung | None) -> int:
    if rung is not None and rung.context:
        return int(rung.context * CHARS_PER_TOKEN * CONTEXT_SHARE)
    return DEFAULT_CONTEXT_CHARS


def fit(sections: list[tuple[str, str]], budget: int) -> tuple[list[str], list[dict[str, Any]]]:
    """Le sezioni in ordine di priorità dentro il budget: intere se ci stanno, tagliate se resta
    abbastanza spazio, escluse altrimenti. Restituisce (testi, resoconto)."""
    order = {name: i for i, name in enumerate(PLAN)}
    kept: list[str] = []
    report: list[dict[str, Any]] = []
    left = budget
    for name, text in sorted(sections, key=lambda s: order.get(s[0], len(PLAN))):
        if not text:
            continue
        if len(text) <= left:
            kept.append(text)
            left -= len(text)
            report.append({"name": name, "chars": len(text), "status": "inclusa"})
        elif left >= MIN_TRUNCATED_CHARS:
            kept.append(text[:left] + "\n[… tagliato per stare nella finestra del modello]")
            report.append({"name": name, "chars": left, "status": "tagliata"})
            left = 0
        else:
            report.append({"name": name, "chars": 0, "status": "esclusa: budget"})
    return kept, report


@dataclass
class AgentContext:
    system: str
    agent_system: str
    tools: list[dict[str, object]]
    # Solo strumenti MCP fuori da un workspace: un modello senza strumenti risponde comunque.
    tools_optional: bool = False
    specialist: str = ""  # slug@versione
    skills: list[str] = field(default_factory=list)
    memory: dict[str, Any] | None = None  # fonti del context engine


async def build_context(
    session: AsyncSession,
    *,
    workspace: Workspace | None,
    request: str,
    tools: list[Tool],
    summary: files.ProjectSummary | None = None,
    header: str = "",
    notes: tuple[str, ...] = (),
    mcp: bool = True,
    tools_optional: bool = False,
    specialist: SpecialistInfo | None = None,
    identity: str = "",
    offered: set[str] | None = None,
    project: bool = True,
    memory: MemoryQuery | None = None,
) -> AgentContext:
    """`header`: chi è l'agente (tavolo), prima di tutto. `notes`: righe della modalità solo per
    i nostri modelli. `identity`: «Lavori come …» dello specialista (chat; al tavolo è già
    nell'intestazione). `offered`: strumenti a cui guardare per scegliere le skill."""
    from app.mcp_client.tools import mcp_tools
    from app.services.chat.context import gather_sections
    from app.services.project import project_block, specialist_block
    from app.tools.extra_tools import with_shell_note

    if workspace is not None:
        system, agent_system = system_prompt(workspace, summary), agent_system_prompt(workspace)
    else:
        system = agent_system = base_system_prompt()
    if header:
        system, agent_system = f"{header}\n\n{system}", f"{header}\n\n{agent_system}"
    for note in notes:
        system += "\n" + note
    schemas: list[dict[str, Any]] = [t.schema() for t in tools]
    await with_shell_note(session, schemas)
    if workspace is None and any(t.name == "web_search" for t in tools):
        note = "\nPuoi cercare sul web con web_search e leggere le pagine con fetch_url."
        system += note
        agent_system += note
    if mcp and (external := await mcp_tools(session, workspace)):
        schemas += [t.schema() for t in external]
        names = sorted({t.description.split(",", 1)[0].lstrip("[") for t in external})
        note = (
            "\nHai anche gli strumenti dei servizi collegati ("
            + ", ".join(names)
            + "): usali quando la richiesta riguarda quei servizi."
        )
        system += note
        agent_system += note
    if instruction := language_instruction(request):
        system += "\n" + instruction
        agent_system += "\n" + instruction

    sections: list[tuple[str, str]] = []
    specialist_ref, skills = "", []
    if specialist is not None:
        notes_block = await specialist_block(session, specialist, request)
        sections.append(("specialist", "\n\n".join(p for p in (identity, notes_block) if p)))
        specialist_ref = specialist.ref
        skills = [k.ref for k in select_skills(specialist, request, offered)]
    if project and workspace is not None:
        sections.append(("project", await project_block(session, workspace, request)))
    context: dict[str, Any] | None = None
    report_extra: list[dict[str, Any]] = []
    if memory is not None:
        wanted = MODE_SECTIONS.get(memory.mode, MODE_SECTIONS["chat"]) & MEMORY_SECTIONS
        if (
            workspace is not None
            and workspace.privacy_policy == "local_only"
            and memory.rung.remote
        ):
            report_extra = [{"name": n, "chars": 0, "status": "esclusa: workspace solo locale"}
                            for n in sorted(wanted)]  # fmt: skip
            wanted = frozenset()
        if workspace is not None and "readme" in wanted:
            readme = await asyncio.to_thread(
                readme_context, workspace.root_path, memory.query,
                min(README_CHARS, budget_chars(memory.rung) // 3),
            )  # fmt: skip
            sections.append(("readme", README_HEAD + readme if readme else ""))
        found = await gather_sections(
            workspace, memory.conversation_id, memory.query, memory.rung, wanted
        )
        sections += [(sec.name, sec.text) for sec in found]
        context = {k: v for sec in found for k, v in sec.sources.items()}
    budget = budget_chars(memory.rung if memory else None)
    kept, report = fit(sections, budget)
    if memory is not None and (context or report or report_extra):
        # Resoconto solo se qualcosa è entrato (o è stato escluso): senza, niente da tracciare.
        context = {**(context or {}), "sections": report + report_extra, "budget_chars": budget}
    for block in kept:
        system += "\n\n" + block
        agent_system += "\n\n" + block
    return AgentContext(system, agent_system, schemas, tools_optional, specialist_ref, skills,
                        context)  # fmt: skip
