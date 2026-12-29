"""Tavolo predefinito (sezioni, agenti, profili) e caricamento."""

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.agents.auto import AUTO
from app.db.models import (
    Team,
    TeamAgent,
    TeamSection,
    Workspace,
)

DEFAULT_SECTIONS = [
    ("Design", "Interfacce, esperienza d'uso, struttura visiva e testi.", "violet"),
    ("Ragionamento", "Analisi del problema, architettura, alternative e piano di lavoro.", "sky"),
    ("Codice", "Implementazione: legge il progetto e propone modifiche ai file.", "emerald"),
    ("Debug", "Trova la causa di errori e stack trace, riproduce con i test.", "rose"),
    ("Revisione", "Controlla il lavoro degli altri: errori, rischi, casi limite, test mancanti.",
     "amber"),
    ("Ricerca e operazioni", "Fonti sul web, build, dipendenze, test e git.", "slate"),
]  # fmt: skip
DEFAULT_AGENTS = [
    ("Ada", "Design", "Designer attenta a semplicità e accessibilità.", False),
    (
        "Leo",
        "Ragionamento",
        "Architetto software pragmatico: preferisce soluzioni semplici.",
        False,
    ),
    ("Max", "Codice", "Sviluppatore preciso: legge il codice prima di modificarlo.", True),
    ("Dario", "Debug", "Investigatore paziente: non si fida delle ipotesi senza prove.", False),
    ("Vera", "Revisione", "Revisora severa ma costruttiva.", False),
    ("Rita", "Ricerca e operazioni", "Ricercatrice: cita sempre le fonti.", False),
    ("Otto", "Ricerca e operazioni", "DevOps prudente: spiega ogni comando.", False),
]
DEFAULT_PROFILES = {"Max": "coding", "Dario": "debug", "Rita": "research", "Otto": "devops"}
READ_ONLY_TOOLS = {"project_summary", "list_dir", "search", "semantic_search", "read_file",
                   "recall", "remember"}  # fmt: skip
MAX_TASKS = 6
# Quanto del lavoro precedente passa al compito successivo (i contesti locali sono piccoli).
PREVIOUS_OUTPUT_CHARS = 4_000


# Chi siede al tavolo di un progetto: ragionamento, codice e revisione. Gli altri riposano
# (si richiamano con un clic, e il suggerimento per richiesta li propone quando servono).
ESSENTIAL = frozenset({"Leo", "Max", "Vera"})


def default_team(
    name: str, workspace_id: uuid.UUID | None, stacks: list[str] | None = None
) -> Team:
    """Tavolo predefinito. Con `stacks` (quelli del progetto, anche vuoti) è composto sul
    progetto: siedono i tre essenziali e lo specialista dello stack; gli altri riposano.
    Senza (None: nessun workspace) siedono tutti."""
    team = Team(name=name, workspace_id=workspace_id, coordinator_model=AUTO)
    sections = {}
    for position, (section_name, description, color) in enumerate(DEFAULT_SECTIONS):
        section = TeamSection(
            id=uuid.uuid4(), name=section_name, description=description, color=color,
            position=position,
        )  # fmt: skip
        sections[section_name] = section
        team.sections.append(section)
    for position, (agent_name, section_name, persona, can_edit) in enumerate(DEFAULT_AGENTS):
        agent = TeamAgent(
            name=agent_name, section_id=sections[section_name].id, model=AUTO, persona=persona,
            can_edit=can_edit, position=position,
            profile=DEFAULT_PROFILES.get(agent_name, "general"),
            seated=stacks is None or agent_name in ESSENTIAL,
            on_call=stacks is not None and agent_name not in ESSENTIAL,
        )  # fmt: skip
        # Collegato tramite la relazione: SQLAlchemy inserisce prima la sezione, poi l'agente.
        sections[section_name].agents.append(agent)
        team.agents.append(agent)
    specialist = _stack_specialist(stacks or [])
    if specialist is not None:
        from app.services.team.agents_catalog import NAMES

        agent = TeamAgent(
            name=next(n for n in NAMES), section_id=sections["Codice"].id, model=AUTO,
            persona=f"{specialist.name} ({', '.join(specialist.stacks)}): conosce a fondo le "
                    "convenzioni e i rischi tipici di questo ambiente e li applica al progetto.",
            can_edit=True, position=len(DEFAULT_AGENTS), profile=specialist.slug, seated=True,
        )  # fmt: skip
        sections["Codice"].agents.append(agent)
        team.agents.append(agent)
    return team


def _stack_specialist(stacks: list[str]):  # noqa: ANN202
    from app.agents.specialists import for_stack

    return for_stack(stacks) if stacks else None


async def team_for_workspace(
    session: AsyncSession, name: str, workspace_id: uuid.UUID | None
) -> Team:
    """Il tavolo predefinito, composto sullo stack del workspace se c'è."""
    from app.services.project import detected_stack

    workspace = await session.get(Workspace, workspace_id) if workspace_id else None
    stacks = await detected_stack(workspace) if workspace else None
    return default_team(name, workspace_id, stacks)


async def load_team(session: AsyncSession, team_id: uuid.UUID) -> Team | None:
    return await session.scalar(
        select(Team)
        .where(Team.id == team_id)
        .options(
            selectinload(Team.sections), selectinload(Team.agents), selectinload(Team.documents)
        )
    )


# --- adattare il tavolo allo stack ---------------------------------------------------------


def table_changes(team: Team, stacks: list[str]) -> list[dict[str, str]]:
    """Cosa cambierebbe al tavolo per adattarlo allo stack del progetto: gli specialisti di un
    altro stack vanno a riposo (restano richiamabili), quello dello stack siede (rimesso se
    riposa, nuovo se manca). Chi è stato tolto a mano non si tocca. Vuoto: già adatto."""
    from app.agents.specialists import all_specialists, for_stack

    wanted = {s.lower() for s in stacks}
    specs = {s.slug: s for s in all_specialists() if s.stacks}
    changes: list[dict[str, str]] = []
    for agent in team.agents:
        spec = specs.get(agent.profile)
        if spec and agent.seated is not False and not wanted & {s.lower() for s in spec.stacks}:
            changes.append({
                "action": "rest", "agent_id": str(agent.id), "name": agent.name,
                "slug": spec.slug,
                "reason": f"è lo specialista {spec.name}, il progetto usa {', '.join(stacks)}",
            })  # fmt: skip
    target = for_stack(stacks) if stacks else None
    if target is not None and not any(
        a.profile == target.slug and a.seated is not False for a in team.agents
    ):
        mine = [a for a in team.agents if a.profile == target.slug]
        if not mine:
            changes.append({
                "action": "add", "agent_id": "", "name": target.name, "slug": target.slug,
                "reason": f"il progetto usa {', '.join(target.stacks)}",
            })  # fmt: skip
        elif any(a.on_call for a in mine):
            agent = next(a for a in mine if a.on_call)
            changes.append({
                "action": "seat", "agent_id": str(agent.id), "name": agent.name,
                "slug": target.slug, "reason": f"il progetto usa {', '.join(target.stacks)}",
            })  # fmt: skip
    return changes


def apply_table_changes(team: Team, changes: list[dict[str, str]]) -> None:
    """Applica le modifiche di `table_changes` (nessuno viene eliminato)."""
    from app.agents.specialists import all_specialists
    from app.services.team.agents_catalog import NAMES

    by_id = {str(a.id): a for a in team.agents}
    for change in changes:
        agent = by_id.get(change["agent_id"])
        if change["action"] == "rest" and agent is not None:
            agent.seated, agent.on_call = False, True
        elif change["action"] == "seat" and agent is not None:
            agent.seated, agent.on_call = True, False
        elif change["action"] == "add":
            spec = next((s for s in all_specialists() if s.slug == change["slug"]), None)
            section = next((s for s in team.sections if s.name == "Codice"), None) or (
                team.sections[0] if team.sections else None
            )
            if spec is None or section is None:
                continue
            taken = {a.name.lower() for a in team.agents}
            name = next((n for n in NAMES if n.lower() not in taken), spec.name[:40])
            added = TeamAgent(
                name=name, section_id=section.id, model=AUTO, profile=spec.slug, can_edit=True,
                persona=f"{spec.name} ({', '.join(spec.stacks)}): conosce a fondo le convenzioni "
                        "e i rischi tipici di questo ambiente e li applica al progetto.",
                position=len(team.agents), seated=True,
            )  # fmt: skip
            team.agents.append(added)  # la sezione c'è già: basta section_id
