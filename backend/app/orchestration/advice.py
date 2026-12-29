"""Consiglio sui modelli del tavolo: dai fatti di un lavoro, quali impostazioni cambiare.

Le motivazioni sono numeri del lavoro (e dello storico, se c'è), mai un testo scritto da un
modello: si possono verificare. Ogni consiglio è un cambio preciso che l'utente applica con un
comando o a mano: partenza Auto di un agente, scala Auto, modello della revisione, cloud.
Si consiglia solo dopo un lavoro scadente (`poor`).
"""

from dataclasses import asdict, dataclass, field
from typing import Any

from app.orchestration.review_model import AUTO_DIFFERENT as AUTO_DIFFERENT_SETTING
from app.orchestration.review_model import family, same_model

EDIT_TOOLS = ("propose_edit", "create_file", "propose_patch")
# Una quota di modifiche fallite da qui in su (con almeno MIN_EDIT_CALLS tentativi) è un segnale.
EDIT_FAILURE_RATE = 0.5
MIN_EDIT_CALLS = 3
# Consumo del budget di token del lavoro oltre cui il lavoro conta come «quasi esaurito».
BUDGET_SHARE = 0.8
# Budget cloud del giorno proposto: almeno questo, o i token dei compiti andati male.
MIN_CLOUD_BUDGET = 100_000


@dataclass
class ModelUse:
    """Come è andato un modello dentro un compito."""

    model: str
    tool_calls: int = 0
    tool_errors: int = 0
    edit_calls: int = 0
    edit_errors: int = 0


@dataclass
class TaskFacts:
    agent_id: str
    agent: str
    agent_model: str  # impostazione dell'agente: "auto" o un modello
    auto_start: str | None
    edits: bool  # può modificare file
    status: str
    models: list[ModelUse]  # nell'ordine in cui hanno lavorato
    proposals: int
    claims_files: bool  # la consegna elenca file
    nudged: bool
    tokens: int = 0
    review: dict[str, Any] | None = None  # chi ha rivisto (solo i compiti di revisione)
    verification: str | None = None
    error: str = ""

    @property
    def escalated(self) -> bool:
        return len({m.model for m in self.models}) > 1


@dataclass
class RunFacts:
    tasks: list[TaskFacts]
    ladder: list[str]  # scala Auto salvata
    available: dict[str, dict[str, Any]]  # modelli disponibili: nome → {remote, capabilities}
    review_setting: str
    cloud_allowed: bool  # privacy del workspace
    consent: bool | None
    cloud_budget: int
    verification: str | None  # esito finale del lavoro
    tokens: int = 0
    token_limit: int = 0
    # Storico (ultimi giorni, altri lavori): per modello, modifiche tentate e fallite.
    history: dict[str, tuple[int, int]] = field(default_factory=dict)


@dataclass
class Advice:
    id: str
    kind: str  # agent_start | ladder_remove | ladder_add | review_model | cloud_budget
    title: str
    reasons: list[str]
    change: dict[str, Any]
    before: str
    after: str
    applied: bool = False

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def _key(model: str) -> str:
    return model.split("+", 1)[0]


def _short(model: str) -> str:
    return model.split("/", 1)[-1]


def _rate(errors: int, calls: int) -> str:
    return f"{errors}/{calls} modifiche fallite"


def warning_signs(facts: RunFacts) -> list[str]:
    """Perché il lavoro è andato male, in fatti. Vuoto: niente da consigliare."""
    signs: list[str] = []
    if facts.verification in ("rejected", "contradicted"):
        signs.append(
            "revisione finale: da correggere"
            if facts.verification == "rejected"
            else "revisione contraddetta dalle prove"
        )
    edits: dict[str, list[int]] = {}  # per agente: compiti, modifiche tentate, fallite
    for t in facts.tasks:
        entry = edits.setdefault(t.agent, [0, 0, 0])
        entry[0] += 1
        entry[1] += sum(m.edit_calls for m in t.models)
        entry[2] += sum(m.edit_errors for m in t.models)
    for agent, (count, calls, errors) in edits.items():
        if calls >= MIN_EDIT_CALLS and errors / calls >= EDIT_FAILURE_RATE:
            where = f" in {count} compiti" if count > 1 else ""
            signs.append(f"{agent}: {_rate(errors, calls)}{where}")
    for t in facts.tasks:
        if t.edits and t.claims_files and not t.proposals:
            signs.append(f"{t.agent} ha descritto modifiche senza proporle")
        if t.edits and t.escalated:
            signs.append(
                f"{t.agent}: Auto è dovuto salire da {_short(t.models[0].model)} a "
                f"{_short(t.models[-1].model)}"
            )
        if t.status == "error":
            signs.append(f"{t.agent}: compito fallito ({t.error[:80]})")
        review = t.review or {}
        chosen = review.get("chosen_model")
        if chosen and not same_model(chosen, str(review.get("reviewer_model") or "")):
            signs.append(f"il revisore scelto ({_short(chosen)}) non è partito")
    if facts.token_limit and facts.tokens >= BUDGET_SHARE * facts.token_limit:
        signs.append(f"token del lavoro: {facts.tokens:,}/{facts.token_limit:,}".replace(",", "."))
    return list(dict.fromkeys(signs))


def advise(facts: RunFacts) -> list[Advice]:
    if not warning_signs(facts):
        return []
    out: list[Advice] = []
    out += _not_available(facts)
    out += _agent_starts(facts)
    out += _review_model(
        facts, removed={a.change["model"] for a in out if a.kind == "ladder_remove"}
    )
    out += _cloud(facts)
    return out


def _index(ladder: list[str], model: str) -> int:
    """Posizione del modello nella scala (con o senza ragionamento), -1 se non c'è."""
    keys = [_key(k) for k in ladder]
    return keys.index(_key(model)) if _key(model) in keys else -1


def _not_available(facts: RunFacts) -> list[Advice]:
    """Gradini che non si possono usare: non installati, o che non sono partiti in questo lavoro."""
    failed: dict[str, str] = {}
    for t in facts.tasks:
        review = t.review or {}
        chosen = str(review.get("chosen_model") or "")
        if chosen and not same_model(chosen, str(review.get("reviewer_model") or "")):
            why = str(review.get("failure") or "")
            failed[_key(chosen)] = f"scelto per la revisione di {t.agent}, non è partito" + (
                f": {why}" if why else ""
            )
    # Un modello che nello stesso lavoro ha risposto (un compito finito) funziona: il problema
    # era altrove, non va tolto (visto dal vivo: Claude scartato come revisore, usato da Max).
    worked = {_key(m.model) for t in facts.tasks if t.status == "done" for m in t.models}
    out = []
    for entry in facts.ladder:
        model = _key(entry)
        if model in worked and model in facts.available:
            continue
        reason = (
            "nella scala ma non è tra i modelli disponibili (rimosso o provider spento)"
            if model not in facts.available
            else failed.get(model)
        )
        if reason is None:
            continue
        after = [e for e in facts.ladder if _key(e) != model]
        # Accesso o credito: il modello va, ma l'account no. Si può sistemare invece di toglierlo.
        account = any(w in reason.lower() for w in ("auth login", "credit", "credito", "api key"))
        title = (f"{_short(model)} non può partire: sistema l'accesso o toglilo dalla scala"
                 if account else f"Togli {_short(model)} dalla scala Auto")  # fmt: skip
        last = ("Per usarlo sistema l'accesso come indicato sopra; «Applica» invece lo toglie "
                "dalla scala, così Auto non perde un gradino." if account
                else "Auto lo prova comunque e perde un gradino: meglio toglierlo.")  # fmt: skip
        out.append(Advice(
            id=f"ladder_remove:{model}", kind="ladder_remove",
            title=title,
            reasons=[f"{_short(model)}: {reason}", last],
            change={"model": model}, before=" → ".join(map(_short, facts.ladder)),
            after=" → ".join(map(_short, after)),
        ))  # fmt: skip
    return out


def _agent_starts(facts: RunFacts) -> list[Advice]:
    """Agenti che modificano e hanno dovuto salire di modello: partono da dove sono arrivati."""
    by_agent: dict[str, list[TaskFacts]] = {}
    for t in facts.tasks:
        if t.edits and t.agent_model == "auto":
            by_agent.setdefault(t.agent_id, []).append(t)
    out = []
    for agent_id, tasks in by_agent.items():
        uses = [m for t in tasks for m in t.models]
        if not uses:
            continue
        # Solo un modello locale come partenza: partire dal cloud peserebbe su ogni lavoro
        # (costo o abbonamento) e un agente CLI lavora in sola lettura.
        local = [m.model for m in uses
                 if _index(facts.ladder, m.model) >= 0
                 and not facts.available.get(_key(m.model), {}).get("remote")]  # fmt: skip
        if not local:
            continue
        reached = max(local, key=lambda m: _index(facts.ladder, m))
        start = uses[0].model
        if _index(facts.ladder, reached) <= max(
            _index(facts.ladder, start), _index(facts.ladder, tasks[0].auto_start or start)
        ):
            if stuck := _rejected_without_climbing(facts, tasks, reached):
                out.append(stuck)
            continue
        low = [m for m in uses if _index(facts.ladder, m.model) < _index(facts.ladder, reached)]
        calls, errors = sum(m.edit_calls for m in low), sum(m.edit_errors for m in low)
        told = sum(t.claims_files and not t.proposals for t in tasks)
        if (
            not (calls and errors / calls >= EDIT_FAILURE_RATE)
            and not told
            and not any(t.nudged for t in tasks)
        ):
            continue  # è salito ma il modello di partenza se la cavava: niente da cambiare
        name = tasks[0].agent
        climbs = sum(t.escalated for t in tasks)
        reasons = []
        if calls:
            reasons.append(f"{_short(start)}: {_rate(errors, calls)} in questo lavoro")
        if told:
            reasons.append(f"{told} compiti con modifiche descritte ma non proposte")
        reasons.append(f"Auto è salito a {_short(reached)} in {climbs} compiti su {len(tasks)}")
        if (hist := facts.history.get(_key(start))) and hist[0]:
            reasons.append(f"storico: {_short(start)} ha {_rate(hist[1], hist[0])} al tavolo")
        reasons.append(
            f"Partendo da {_short(reached)} si evitano i tentativi a vuoto; le salite restano."
        )
        out.append(Advice(
            id=f"agent_start:{agent_id}", kind="agent_start",
            title=f"{name}: in Auto parti da {_short(reached)}", reasons=reasons,
            change={"agent_id": agent_id, "auto_start": _key(reached)},
            before=f"Auto, partenza stimata ({_short(start)})",
            after=f"Auto da {_short(reached)}",
        ))  # fmt: skip
    return out


def _rejected_without_climbing(
    facts: RunFacts, tasks: list[TaskFacts], reached: str
) -> Advice | None:
    """L'autore è stato bocciato in tutti i giri restando sullo stesso modello (visto dal vivo:
    tre giri con qwen3:8b, tutti da correggere): parte dal gradino locale successivo."""
    if facts.verification != "rejected" or len(tasks) < 2:
        return None
    index = _index(facts.ladder, reached)
    nexts = [
        _key(e) for e in facts.ladder[index + 1 :]
        if _key(e) in facts.available and not facts.available[_key(e)].get("remote")
        and {"tools", "agent"} & set(facts.available[_key(e)].get("capabilities") or [])
        and _key(e) != _key(reached)
    ]  # fmt: skip
    if not nexts:
        return None
    target, name = nexts[0], tasks[0].agent
    calls = sum(m.edit_calls for t in tasks for m in t.models)
    errors = sum(m.edit_errors for t in tasks for m in t.models)
    reasons = [f"La revisione ha bocciato tutti i {len(tasks)} giri di {name}, sempre con "
               f"{_short(reached)}"]  # fmt: skip
    if calls:
        reasons.append(f"{_short(reached)}: {_rate(errors, calls)} in questo lavoro")
    reasons.append(f"Partendo da {_short(target)}, il gradino locale successivo, il lavoro arriva "
                   "a un modello più capace prima di finire i giri di correzione.")  # fmt: skip
    return Advice(
        id=f"agent_start:{tasks[0].agent_id}", kind="agent_start",
        title=f"{name}: in Auto parti da {_short(target)}", reasons=reasons,
        change={"agent_id": tasks[0].agent_id, "auto_start": target},
        before=f"Auto, partenza stimata ({_short(reached)})", after=f"Auto da {_short(target)}",
    )  # fmt: skip


def _review_model(facts: RunFacts, removed: set[str]) -> list[Advice]:
    """La revisione è finita sullo stesso modello dell'autore. Se nella scala (tolti i gradini
    da togliere) c'è già un modello di un'altra famiglia, con «auto-diverso» la prossima volta lo
    sceglie da solo: niente da cambiare. Altrimenti: «auto-diverso» se l'impostazione è un'altra,
    oppure un modello locale di un'altra famiglia da aggiungere alla scala."""
    reviews = [t for t in facts.tasks if t.review]
    review = reviews[-1].review if reviews else None
    if not review or not review.get("same_model"):
        return []
    who = reviews[-1].agent
    authors = [str(a) for a in review.get("author_models") or []]
    available = facts.available

    def usable(model: str) -> bool:
        info = available.get(model) or {}
        caps = set(info.get("capabilities") or [])
        return bool(info) and not info.get("remote") and bool({"tools", "agent"} & caps)

    def other_family(model: str) -> bool:
        return all(family(model) != family(a) for a in authors)

    in_ladder = [_key(e) for e in facts.ladder if _key(e) not in removed and usable(_key(e))]
    candidate = next((m for m in in_ladder if other_family(m)), None)
    reviewer = _short(str(review.get("reviewer_model") or ""))
    first = f"{who} ha rivisto con lo stesso modello dell'autore ({reviewer})"
    if facts.review_setting != AUTO_DIFFERENT_SETTING:
        if candidate is None:
            return []
        return [Advice(
            id="review_model:auto-diverso", kind="review_model",
            title="Revisione con un modello diverso dall'autore",
            reasons=[first, f"Con «auto-diverso» la revisione sceglie un'altra famiglia, oggi "
                     f"{_short(candidate)}."],
            change={"review_model": AUTO_DIFFERENT_SETTING}, before=facts.review_setting,
            after=AUTO_DIFFERENT_SETTING,
        )]  # fmt: skip
    if candidate is not None:
        return []  # la scala ha già un'alternativa: la prossima revisione la usa da sola
    extra = sorted(m for m in available if usable(m) and other_family(m)
                   and m not in {_key(e) for e in facts.ladder})  # fmt: skip
    if not extra:
        return []
    pick = extra[0]
    locals_end = sum(1 for e in facts.ladder if not available.get(_key(e), {}).get("remote"))
    after = [*facts.ladder[:locals_end], pick, *facts.ladder[locals_end:]]
    return [Advice(
        id=f"ladder_add:{pick}", kind="ladder_add",
        title=f"Aggiungi {_short(pick)} alla scala per la revisione",
        reasons=[first, "Nella scala non c'è un modello locale di un'altra famiglia: la "
                 "revisione non può essere indipendente.",
                 f"{_short(pick)} è installato, usa gli strumenti ed è di un'altra famiglia."],
        change={"model": pick, "position": locals_end},
        before=" → ".join(map(_short, facts.ladder)), after=" → ".join(map(_short, after)),
    )]  # fmt: skip


def _cloud(facts: RunFacts) -> list[Advice]:
    """Il modello locale più capace non è bastato: un gradino cloud con strumenti, o il budget
    per usarlo senza la domanda. Mai attivato da solo: serve «Applica»."""
    if not facts.cloud_allowed:
        return []
    available = facts.available
    local = [_key(e) for e in facts.ladder
             if _key(e) in available and not available[_key(e)].get("remote")]  # fmt: skip
    if not local:
        return []
    top = local[-1]
    stuck = [
        t for t in facts.tasks
        if t.edits and t.models and _key(t.models[-1].model) == top
        and ((t.claims_files and not t.proposals) or t.models[-1].edit_errors)
    ]  # fmt: skip
    if not stuck:
        return []
    names = ", ".join(sorted({t.agent for t in stuck}))
    remote_in_ladder = [_key(e) for e in facts.ladder
                        if facts.available.get(_key(e), {}).get("remote")]  # fmt: skip
    with_tools = [m for m in remote_in_ladder
                  if "tools" in (facts.available[m].get("capabilities") or [])]  # fmt: skip
    if not with_tools:
        candidates = sorted(
            (n for n, i in facts.available.items()
             if i.get("remote") and "tools" in (i.get("capabilities") or [])),
            key=lambda n: (0 if "code" in n else 1, n),
        )  # fmt: skip
        if candidates:
            pick = candidates[0]
            # Dopo i locali, prima degli agenti CLI (sola lettura: i loro diff vanno convertiti).
            agents = [
                e
                for e in facts.ladder
                if "agent" in (facts.available.get(_key(e), {}).get("capabilities") or [])
            ]
            position = facts.ladder.index(agents[0]) if agents else len(facts.ladder)
            after = [*facts.ladder[:position], pick, *facts.ladder[position:]]
            return [Advice(
                id=f"ladder_add:{pick}", kind="ladder_add",
                title=f"Aggiungi {_short(pick)} alla scala Auto",
                reasons=[f"{names}: anche {_short(top)}, il locale più capace, non è riuscito "
                         "a proporre le modifiche",
                         "Nella scala non c'è un modello cloud con strumenti (gli agenti CLI "
                         "lavorano in sola lettura).",
                         f"{_short(pick)} chiama propose_edit come i modelli locali; Auto lo usa "
                         "solo dopo i locali e con il tuo consenso."],
                change={"model": pick, "position": position},
                before=" → ".join(map(_short, facts.ladder)),
                after=" → ".join(map(_short, after)),
            )]  # fmt: skip
        return []
    if facts.consent or facts.cloud_budget > 0:
        return []
    spent = sum(t.tokens for t in stuck)
    budget = max(MIN_CLOUD_BUDGET, -(-spent // 50_000) * 50_000)
    return [Advice(
        id="cloud_budget", kind="cloud_budget",
        title=f"Budget cloud di {budget:,} token al giorno".replace(",", "."),
        reasons=[f"{names}: {_short(top)}, il locale più capace, non è bastato",
                 f"Il cloud ({', '.join(map(_short, with_tools))}) era nella scala ma non "
                 "permesso per questo lavoro.",
                 f"I compiti andati male hanno usato {spent:,} token: con questo budget Auto "
                 "sale al cloud senza chiedere, fino al tetto del giorno.".replace(",", ".")],
        change={"cloud_budget_tokens": budget}, before="0 (chiede ogni volta)",
        after=f"{budget:,} token al giorno".replace(",", "."),
    )]  # fmt: skip
