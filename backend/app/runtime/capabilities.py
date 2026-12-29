"""Capacità degli agenti: un solo resolver per chat, tavolo e routine (Q1).

Le capacità sono sette: `read`, `edit`, `commands`, `web`, `tasks`, `memory`, `mcp`. Il resolver
restituisce l'insieme **effettivo** (con il motivo di ogni sì e di ogni no) e gli strumenti si
ricavano **solo** da lì: nessun altro modulo compone elenchi di strumenti.

- **Chat:** capacità dal contesto della chat (workspace, impostazioni). Lo specialista scelto
  aggiunge conoscenze, istruzioni e skill, mai toglie né concede capacità.
- **Agente del tavolo:** capacità dal profilo di base dell'agente (o dello specialista che è il
  suo profilo) più il permesso «può proporre modifiche», poi il contesto del compito. Lo
  specialista assegnato per il compito ha lo stesso profilo di base: non concede privilegi.
- **Routine:** la regola della chat o del tavolo, secondo come viene eseguita.

Una capacità **non è un'autorizzazione definitiva**: policy (`security/policy.decide`),
approvazioni, privacy e controlli sulla singola azione restano obbligatori. Avere `mcp` non
permette scritture MCP libere; avere `commands` non salta la lista ammessa né la conferma.
"""

import re
from dataclasses import dataclass, field
from typing import Literal

from app.agents.profiles import PROFILES, profile_of
from app.agents.specialists import get_specialist
from app.tools.base import Tool

CAPABILITIES = ("read", "edit", "commands", "web", "tasks", "memory", "mcp")

# Strumenti interni per capacità (gli strumenti MCP arrivano dai server collegati).
CAPABILITY_TOOLS: dict[str, tuple[str, ...]] = {
    "read": ("project_summary", "list_dir", "search", "semantic_search", "read_file", "git_log",
             "git_show", "search_history"),
    "memory": ("recall", "remember"),
    "edit": ("propose_edit", "create_file", "withdraw_edit"),
    "commands": ("run_command",),
    "tasks": ("add_task", "list_tasks", "complete_task"),
    "web": ("web_search", "fetch_url"),
    "mcp": (),
}  # fmt: skip

# Lavorano sui file o sulla memoria del progetto: servono un workspace.
NEEDS_WORKSPACE = frozenset({"read", "edit", "commands", "tasks", "memory"})
# La chat: l'utente è presente e ogni modifica o comando resta da approvare.
CHAT = frozenset(CAPABILITIES)

LABELS = {
    "read": "leggere il progetto",
    "edit": "proporre modifiche",
    "commands": "eseguire comandi",
    "web": "cercare sul web",
    "tasks": "gestire le attività",
    "memory": "ricordare e richiamare",
    "mcp": "usare i servizi collegati",
}


@dataclass(frozen=True)
class Capabilities:
    granted: frozenset[str]
    # Per ogni capacità: perché c'è o perché manca.
    reasons: dict[str, str] = field(default_factory=dict)

    def __contains__(self, capability: object) -> bool:
        return capability in self.granted

    def as_dict(self) -> dict[str, object]:
        return {"granted": sorted(self.granted, key=CAPABILITIES.index), "reasons": self.reasons}


def _base(profile: str | None) -> tuple[frozenset[str], str]:
    spec = get_specialist(profile)
    name = spec.base_profile if spec else (profile or "general")
    base = PROFILES.get(name, PROFILES["general"])
    return base.capabilities, f"profilo {base.label}"


def resolve(
    *,
    mode: Literal["chat", "agent"],
    profile: str | None = None,
    can_edit: bool = False,
    workspace: bool,
    web_enabled: bool,
    image: bool = False,
) -> Capabilities:
    """Capacità effettive di chi agisce, con i motivi. `profile` conta solo per gli agenti: in
    chat lo specialista non cambia le capacità."""
    if mode == "chat":
        base, source = CHAT, "chat"
    else:
        base, source = _base(profile)
    granted: set[str] = set()
    reasons: dict[str, str] = {}
    for capability in CAPABILITIES:
        permitted = capability == "edit" and mode == "agent" and can_edit and capability not in base
        if image:
            reasons[capability] = "no: modalità Immagine, niente strumenti"
        elif capability not in base and not permitted:
            reasons[capability] = f"no: non nel {source}"
        elif capability in NEEDS_WORKSPACE and not workspace:
            reasons[capability] = "no: serve un workspace"
        elif capability == "web" and not web_enabled:
            reasons[capability] = "no: ricerca web spenta nelle impostazioni"
        else:
            granted.add(capability)
            reasons[capability] = (
                "sì: permesso «può proporre modifiche»" if permitted else (f"sì: {source}")
            )
    return Capabilities(frozenset(granted), reasons)


GIT_TOOLS = frozenset({"git_log", "git_show"})


def tools_for(capabilities: Capabilities, *, git: bool = True) -> list[Tool]:
    """Gli strumenti interni delle capacità concesse, nell'ordine del registro. Senza `git`
    (il progetto non è un repository) niente storia dei commit: non ha cosa mostrare e i modelli
    ci spendono i passi."""
    from app.tools.workspace_tools import registry

    wanted = {name for c in capabilities.granted for name in CAPABILITY_TOOLS[c]}
    if not git:
        wanted -= GIT_TOOLS
    return [tool for name, tool in registry().items() if name in wanted]


# Al tavolo, strumenti che servono solo se la richiesta ne parla: altrimenti i modelli ci spendono
# passi (visto nei lavori più pesanti: attività, cronologia e ricordi per correggere un bug).
ON_REQUEST_TOOLS: tuple[tuple[re.Pattern[str], frozenset[str]], ...] = (
    (
        re.compile(r"attivit|promemoria|\btodo\b|\btask\b", re.I),
        frozenset({"add_task", "list_tasks", "complete_task"}),
    ),
    (
        re.compile(r"ricord|memori|cronologia|l'altra volta|avevamo|precedent|in passato", re.I),
        frozenset({"recall", "remember", "search_history"}),
    ),
)


def for_request(tools: list[Tool], request: str) -> list[Tool]:
    """Via gli strumenti di cui la richiesta non parla."""
    unneeded = {
        name for pattern, names in ON_REQUEST_TOOLS if not pattern.search(request) for name in names
    }
    return [t for t in tools if t.name not in unneeded]


def edits(profile: str | None, can_edit: bool) -> bool:
    """L'agente modifica file (per profilo o per permesso): serve a chi decide le revisioni."""
    return can_edit or "edit" in profile_of(profile).capabilities


def cli_patch_tool() -> dict[str, object]:
    """Schema di propose_patch: con la capacità «edit», i diff che un agente CLI (sola lettura)
    scrive nella risposta diventano proposte. Non è offerto ai modelli: lo chiama il sistema."""
    from app.tools.workspace_tools import registry

    return registry()["propose_patch"].schema()


def cli_withdraw_tool() -> dict[str, object]:
    """Schema di withdraw_edit per il sistema: lo chiama per conto di un agente CLI."""
    from app.tools.workspace_tools import registry

    return registry()["withdraw_edit"].schema()
