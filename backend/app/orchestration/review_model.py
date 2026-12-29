"""Il modello del revisore (Q4): diverso dall'autore quando è possibile, dichiarato quando no.

Ordine fisso:

1. **privacy** — workspace solo locale → solo modelli locali; senza consenso al cloud → solo locali;
2. **compatibilità e capacità** — se la revisione deve lanciare i test, modelli con gli strumenti;
3. **budget** — tetto di spesa e soglie per provider (Q3);
4. **diversità** — un modello diverso da quelli degli autori, preferendo un'altra famiglia e un
   altro provider;
5. altrimenti **lo stesso modello**, dichiarato.

I punti 1–3 li applicano già la scala dei modelli (`resolve_ladder`: privacy, capacità, tetto,
soglie) e il consenso del lavoro: qui arrivano solo candidati ammessi, e si sceglie fra loro. Le
prove continuano a decidere l'esito (`orchestration/verify`): il modello cambia chi giudica, non
come si decide.

Impostazione del tavolo (`teams.review_model`): `auto-diverso` (predefinito), `agent` (il modello
dell'agente che rivede, come prima) o un modello preciso.
"""

import re
from collections.abc import Callable
from dataclasses import dataclass, field

from app.agents.auto import Rung
from app.runtime.limits import provider_of

AUTO_DIFFERENT = "auto-diverso"
AGENT = "agent"


@dataclass(frozen=True)
class ReviewerChoice:
    ladder: list[Rung]
    reason: str
    same_as_author: bool
    author_models: list[str] = field(default_factory=list)

    @property
    def reviewer_model(self) -> str:
        return self.ladder[0].model if self.ladder else ""

    def as_dict(self) -> dict[str, object]:
        return {"author_models": self.author_models, "reviewer_model": self.reviewer_model,
                "same_model": self.same_as_author, "reason": self.reason}  # fmt: skip


def family(model: str) -> str:
    """`@ollama/qwen3:8b` → `qwen`; `@or/claude-sonnet` → `claude`."""
    name = model.split("/", 1)[-1].lower()
    match = re.match(r"[a-z]+", name)
    return match.group(0) if match else name


def same_model(a: str, b: str) -> bool:
    """Lo stesso modello, con o senza il prefisso del provider."""
    return a == b or a.split("/", 1)[-1] == b.split("/", 1)[-1]


def choose_reviewer(
    candidates: list[Rung],
    author_models: list[str],
    setting: str = AUTO_DIFFERENT,
    unavailable: Callable[[Rung], bool] = lambda _rung: False,
) -> ReviewerChoice:
    """`candidates`: gradini già ammessi (privacy, capacità, budget), nell'ordine della scala.
    `unavailable`: modelli da non scegliere ora (in errore poco fa: piano, limite, servizio)."""
    authors = [m for m in author_models if m]
    if not candidates:
        return ReviewerChoice([], "nessun modello disponibile per la revisione", False, authors)

    def same_as_author(rung: Rung) -> bool:
        return any(same_model(rung.model, a) for a in authors)

    if setting == AGENT or not authors:
        first = candidates[0]
        why = (
            "modello dell'agente che rivede" if setting == AGENT else "nessun autore da confrontare"
        )
        return ReviewerChoice(candidates, why, same_as_author(first), authors)
    # In errore poco fa (es. «tool calling restricted on your plan»): non si sceglie, se c'è
    # un'alternativa (visto dal vivo: scelto gemma già in errore, poi rivedeva l'autore stesso).
    different = [r for r in candidates if not same_as_author(r) and not unavailable(r)] or [
        r for r in candidates if not same_as_author(r)
    ]
    if not different:
        return ReviewerChoice(
            candidates,
            "nessun modello diverso ammesso (privacy, capacità o budget): stesso modello "
            "dell'autore",
            True,
            authors,
        )
    author_families = {family(a) for a in authors}
    author_providers = {provider_of(a) for a in authors}
    order = {id(r): i for i, r in enumerate(candidates)}
    # Non più debole dell'autore: la scala va dal più leggero al più capace. Visto dal vivo: con
    # Claude come autore, «diverso» sceglieva qwen3:8b, che ha approvato inventando verifiche.
    author_rank = max((i for i, r in enumerate(candidates) if same_as_author(r)), default=-1)

    def weaker(r: Rung) -> bool:
        return order[id(r)] < author_rank

    chosen = min(
        different,
        key=lambda r: (weaker(r), family(r.model) in author_families,
                       provider_of(r.model) in author_providers,
                       # tra i più deboli il più capace, tra gli altri il più leggero
                       -order[id(r)] if weaker(r) else order[id(r)]),
    )  # fmt: skip
    reason = (
        "modello di un'altra famiglia rispetto all'autore"
        if family(chosen.model) not in author_families
        else "modello diverso da quello dell'autore"
    ) + ("; il più capace tra quelli ammessi (l'autore è il gradino più alto)" if weaker(chosen)
         else "")  # fmt: skip
    # Riserva (se il revisore non ce la fa e Auto sale): prima i gradini sopra di lui, poi quelli
    # sotto dal più forte. Visto dal vivo: da bonsai-2:27b si «saliva» a qwen3:8b, più debole
    # dell'autore (Claude), che ha scritto una revisione senza senso.
    # Mai l'autore stesso: un modello che rivede il proprio lavoro non aggiunge niente e costa due
    # volte (visto dal vivo: Claude che rivedeva le modifiche di Claude). Se nessun diverso
    # risponde, la revisione non si fa e l'esito lo dice.
    at = order[id(chosen)]
    reserve = [r for r in [*candidates[at + 1 :], *candidates[:at][::-1]] if not same_as_author(r)]
    return ReviewerChoice([chosen, *reserve], reason, False, authors)
