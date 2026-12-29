"""Agenti da proporre per il tavolo: quelli di sistema che mancano, e agenti nuovi generati da
una descrizione (nome, personalità e competenze, specialista) da un modello locale.

Niente si salva da qui: sono proposte che l'utente rivede nel dialogo dell'agente."""

import json
import re
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.auto import AUTO
from app.agents.language import detect_language
from app.agents.profiles import PROFILES, profile_of
from app.agents.specialists import all_specialists
from app.db.models import Team, TeamSection
from app.llm.base import ChatMessage, ModelProvider, ProviderError
from app.services.team.planning import collect_text
from app.services.team.setup import DEFAULT_AGENTS, DEFAULT_PROFILES

NAME_MAX = 60
PERSONA_MAX = 600


def missing_system_agents(team: Team) -> list[dict[str, Any]]:
    """Gli agenti di sistema (Ada, Leo, Max, …) senza un agente con lo stesso nome nel tavolo
    (anche fuori dal tavolo: quelli si rimettono, non si duplicano)."""
    present = {a.name.strip().lower() for a in team.agents}
    return [
        {
            "name": name,
            "persona": persona,
            "profile": DEFAULT_PROFILES.get(name, "general"),
            "can_edit": can_edit,
            "section": section,
        }  # fmt: skip
        for name, section, persona, can_edit in DEFAULT_AGENTS
        if name.lower() not in present
    ]


def _taken_names(team: Team) -> list[str]:
    """Nomi da non riusare: gli agenti del tavolo e quelli di sistema (si propongono a parte)."""
    names = [a.name.strip() for a in team.agents] + [name for name, *_ in DEFAULT_AGENTS]
    return list(dict.fromkeys(names))


def _profiles() -> dict[str, str]:
    """slug → descrizione breve degli specialisti attivi (o dei profili storici)."""
    specs = [s for s in all_specialists() if s.enabled]
    if specs:
        return {s.slug: f"{s.name}" + (f" ({', '.join(s.stacks)})" if s.stacks else "")
                for s in specs}  # fmt: skip
    return {slug: slug for slug in PROFILES}


def generate_messages(
    description: str, team: Team, section: TeamSection | None, profiles: dict[str, str]
) -> list[ChatMessage]:
    names = ", ".join(_taken_names(team))
    where = f" nella sezione «{section.name}» ({section.description})" if section else ""
    system = "\n".join([
        f"Crei un agente per il tavolo di lavoro «{team.name}»{where}.",
        f"Agenti già presenti (non riusare questi nomi): {names}.",
        "Specialisti disponibili (scegline uno per \"profile\", con lo slug esatto):",
        *[f"- {slug}: {label}" for slug, label in profiles.items()],
        "",
        "Rispondi SOLO con un oggetto JSON, senza altro testo:",
        '{"name": "<nome di persona breve>", "persona": "<carattere e competenze in '
        '1-3 frasi, concrete: cosa sa fare, come lavora, cosa evita>", "profile": "<slug>", '
        '"can_edit": <true solo se deve modificare i file del progetto>}',
        f"Scrivi in {detect_language(description) or 'Italian'}.",
    ])  # fmt: skip
    return [ChatMessage("system", system), ChatMessage("user", description)]


def parse_generated(
    text: str, team: Team, profiles: dict[str, str], description: str
) -> dict[str, Any]:
    """Proposta pulita dal JSON del modello: specialista esistente, nome libero nel tavolo."""
    match = re.search(r"\{.*\}", text, re.S)
    try:
        data = json.loads(match.group(0)) if match else {}
    except json.JSONDecodeError:
        data = {}
    if not isinstance(data, dict):
        data = {}
    name = re.sub(r"\s+", " ", str(data.get("name") or "")).strip()[:NAME_MAX] or "Nuovo agente"
    taken = {n.lower() for n in _taken_names(team)}
    base, n = name, 2
    while name.lower() in taken:
        name, n = f"{base} {n}"[:NAME_MAX], n + 1
    profile = str(data.get("profile") or "general").strip().lower()
    if profile not in profiles:
        profile = "general" if "general" in profiles else next(iter(profiles), "general")
    persona = (
        str(data.get("persona") or "").strip()[:PERSONA_MAX] or description.strip()[:PERSONA_MAX]
    )
    can_edit = data.get("can_edit") is True or profile_of(profile).edit
    return {"name": name, "persona": persona, "profile": profile, "can_edit": can_edit,
            "section": None}  # fmt: skip


async def generate(
    session: AsyncSession,
    provider: ModelProvider,
    team: Team,
    description: str,
    section: TeamSection | None,
) -> dict[str, Any]:
    """Un agente nuovo dalla descrizione, con il primo modello locale della scala Auto (veloce;
    il risultato si rivede comunque prima di salvarlo)."""
    from app.services.chat import resolve_ladder

    normalize = getattr(provider, "normalize", lambda ref: ref)
    ladder = await resolve_ladder(
        session, AUTO, await provider.list_models(), None, think=False, normalize=normalize,
        needs_tools=False,
    )  # fmt: skip
    rung = next((r for r in ladder if not r.remote), None)
    if rung is None:
        raise ProviderError("Nessun modello locale nella scala Auto per generare l'agente")
    profiles = _profiles()
    text = await collect_text(
        provider, rung.model, generate_messages(description, team, section, profiles),
        False if "thinking" in rung.capabilities else None,
    )  # fmt: skip
    return parse_generated(text, team, profiles, description)


# --- specialisti per la richiesta -----------------------------------------------------------

# Parole che chiedono uno specialista generico (gli specialisti di stack hanno le loro).
GENERIC_KEYWORDS: dict[str, tuple[str, ...]] = {
    "debug": ("errore", "bug", "stack trace", "eccezione", "crash", "non funziona", "si rompe"),
    "research": ("cerca sul web", "documentazione ufficiale", "fonti", "confronta le librerie"),
    "devops": ("deploy", "docker", "pipeline", "dipendenze", "build", "git "),
}
# Sezione di sistema in cui siede uno specialista, per profilo di base.
SECTION_FOR = {"coding": "Codice", "debug": "Debug", "research": "Ricerca e operazioni",
               "devops": "Ricerca e operazioni"}  # fmt: skip
NAMES = ("Bruno", "Carla", "Elio", "Franca", "Gino", "Irene", "Lia", "Nico", "Olga", "Pia",
         "Sara", "Teo", "Ugo", "Zoe")  # fmt: skip


def suggest_specialists(team: Team, request: str, stacks: list[str]) -> list[dict[str, Any]]:
    """Specialisti utili alla richiesta che il tavolo non ha al lavoro: quelli dello stack del
    progetto o nominati dalla richiesta (parole chiave), e i generici (debug, ricerca, devops)
    se la richiesta li chiede. Se un agente con quello specialista è fuori dal tavolo, si
    propone di rimetterlo; altrimenti una bozza di agente da rivedere."""
    from app.agents.specialists import _mentions, candidates_for_stack, keywords_of

    text = request.lower()
    seated = {a.profile for a in team.agents if a.seated is not False}
    wanted: dict[str, str] = {}
    for spec in candidates_for_stack(stacks):
        wanted[spec.slug] = f"il progetto usa {', '.join(spec.stacks)}"
    for spec in all_specialists():
        if not spec.enabled or not spec.stacks or spec.slug in wanted:
            continue
        words = sorted(w for w in keywords_of(spec) if _mentions(text, w))
        if words:
            wanted[spec.slug] = "la richiesta parla di " + ", ".join(words[:3])
    for slug, words in GENERIC_KEYWORDS.items():
        found = [w for w in words if w.strip() in text]
        if found and slug not in wanted:
            wanted[slug] = "la richiesta parla di " + ", ".join(w.strip() for w in found[:3])
    specs = {s.slug: s for s in all_specialists()}
    sections = {s.name.lower(): s for s in team.sections}
    taken = {n.lower() for n in _taken_names(team)}
    free = [n for n in NAMES if n.lower() not in taken]
    out: list[dict[str, Any]] = []
    for slug, reason in wanted.items():
        spec = specs.get(slug)
        if spec is None or not spec.enabled or slug in seated:
            continue
        parked = next((a for a in team.agents if a.profile == slug and a.seated is False), None)
        if parked is not None:
            out.append({
                "slug": slug, "name": spec.name, "reason": reason, "agent_id": str(parked.id),
                "agent_name": parked.name, "draft": None,
            })  # fmt: skip
            continue
        section = sections.get(SECTION_FOR.get(spec.base_profile, "").lower()) or (
            sorted(team.sections, key=lambda s: s.position)[0] if team.sections else None
        )
        stack = f" ({', '.join(spec.stacks)})" if spec.stacks else ""
        out.append({"slug": slug, "name": spec.name, "reason": reason, "agent_id": None,
                    "agent_name": None, "draft": {
            "name": free.pop(0) if free else spec.name[:NAME_MAX],
            "persona": f"{spec.name}{stack}: conosce a fondo le convenzioni e i rischi tipici "
                       "di questo ambiente e li applica al progetto.",
            "profile": slug, "can_edit": profile_of(slug).edit,
            "section_id": str(section.id) if section else None,
        }})  # fmt: skip
    return out
