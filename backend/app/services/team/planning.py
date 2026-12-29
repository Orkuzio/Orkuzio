"""Piano del coordinatore: elenco degli agenti, messaggi e lettura del piano."""

import json
import logging
import re
import uuid
from collections.abc import Callable
from contextlib import aclosing
from dataclasses import dataclass, replace
from pathlib import Path

from app.agents.auto import Rung
from app.agents.language import output_rule
from app.agents.profiles import profile_of
from app.db.models import (
    Team,
    TeamAgent,
    TeamSection,
    Workspace,
)
from app.llm.base import ChatMessage, ModelProvider, ProviderError, TextDelta, ThinkingDelta
from app.services.chat import (
    LANGUAGE_RULE,
)
from app.services.team.names import restore_names
from app.services.team.setup import MAX_TASKS

log = logging.getLogger(__name__)

# --- piano del coordinatore ------------------------------------------------------------------


@dataclass(frozen=True)
class PlannedTask:
    agent: TeamAgent
    section: TeamSection
    instruction: str
    # Posizioni (0-based) dei compiti precedenti di cui serve il risultato. I compiti che non
    # dipendono l'uno dall'altro possono lavorare insieme (se usano modelli cloud).
    depends_on: tuple[int, ...] = ()
    # Giri di revisione: istruzione di partenza e numero del giro (0 = piano iniziale).
    origin: str = ""
    round: int = 0
    # Criteri di accettazione: come si capisce che il compito è fatto bene (li vede chi rivede).
    criteria: str = ""


def seated(team: Team) -> list[TeamAgent]:
    """Gli agenti al tavolo: quelli tolti (fuori dal tavolo) non ricevono compiti."""
    return [a for a in team.agents if a.seated is not False]


RESTING = " [a riposo: lo scegli solo se la richiesta lo richiede, il sistema lo rimette al tavolo]"


def callable_agents(team: Team) -> list[TeamAgent]:
    """Seduti e a riposo richiamabili (non quelli tolti dall'utente)."""
    return [a for a in team.agents if a.seated is not False or a.on_call]


def table_note(team: Team, planned: list[PlannedTask], request: str, stacks: list[str]) -> str:
    """Il tavolo per questa richiesta, in una frase per il piano: chi lavora, chi torna dal
    riposo, quali specialisti mancano o riposano pur servendo, quanti restano fuori."""
    from app.services.team.agents_catalog import suggest_specialists

    chosen = {t.agent.id: t.agent for t in planned}
    parts = [
        f"Lavorano: {', '.join(f'{a.name} ({_section_name(team, a)})' for a in chosen.values())}"
    ]
    recalled = [a.name for a in chosen.values() if a.seated is False]
    if recalled:
        parts.append(f"richiamo dal riposo: {', '.join(recalled)}")
    missing, resting = [], []
    for s in suggest_specialists(team, request, stacks):
        if s["agent_id"] is None:
            missing.append(f"{s['name']} ({s['reason']})")
        elif uuid.UUID(s["agent_id"]) not in chosen:
            resting.append(f"{s['agent_name']} ({s['reason']})")
    if missing:
        parts.append(f"manca, si aggiunge dal tavolo: {', '.join(missing)}")
    if resting:
        parts.append(f"a riposo ma utile: {', '.join(resting)}")
    outside = len(callable_agents(team)) - len(chosen)
    if outside > 0:
        parts.append(f"{outside} agenti restano fuori da questo lavoro")
    return "Tavolo proposto — " + "; ".join(parts) + "."


def _section_name(team: Team, agent: TeamAgent) -> str:
    return next((s.name for s in team.sections if s.id == agent.section_id), "")


def roster(
    team: Team, exclude: frozenset[uuid.UUID] = frozenset(), with_resting: bool = False
) -> str:
    sections = {s.id: s for s in team.sections}
    lines = []
    for agent in callable_agents(team) if with_resting else seated(team):
        section = sections.get(agent.section_id)
        if section is None or agent.id in exclude:
            continue
        profile = profile_of(agent.profile)
        edits = agent.can_edit or profile.edit
        rights = "può proporre modifiche ai file" if edits else "non modifica file"
        extra = []
        if profile.commands:
            extra.append("può lanciare test e comandi ammessi")
        if profile.web:
            extra.append("può cercare sul web")
        abilities = "; ".join([rights, *extra])
        persona = f" {agent.persona}" if agent.persona else ""
        lines.append(f"- {agent.name} [profilo {profile.label}] — sezione «{section.name}» "
                     f"({section.description}); {abilities}.{persona}"
                     + (RESTING if agent.seated is False else ""))  # fmt: skip
    return "\n".join(lines)


# Una funzione nuova: le regole del README non servono a capire la richiesta e fanno solo dividere
# il lavoro in più compiti (misurato su park-6: da 2 a 4 o 5). L'architetto le riceve comunque.
NEW_FEATURE = re.compile(
    r"\s*(?:aggiung(?:i|ere|iamo)|crea(?:re)?|implementa(?:re)?|introduc(?:i|ere)|add|create|implement)\b",
    re.I,
)


COPY_RULE = (
    "Copia dalla richiesta, lettera per lettera, nomi, firme, parametri, codici e tipi di "
    "errore. Il codice non lo hai letto: non inventare che forma hanno gli oggetti del "
    "progetto (se la richiesta non lo dice, scrivi «come sono definiti nel progetto»). Non "
    "aggiungere requisiti, casi particolari o formati che la richiesta non chiede, nemmeno "
    "nei criteri: chi scrive ci perde tempo e fa altro. Se la richiesta non nomina i file, non "
    "limitare il lavoro a un file («modifica solo X»): il punto giusto lo trova chi legge il "
    "codice."
)


def decisions_note(decisions: str) -> str:
    if not decisions:
        return (
            "\n\nSe la richiesta rimanda a decisioni o convenzioni del progetto, non le conosci: "
            "scrivi di rispettare quelle registrate, che gli agenti ricevono, senza inventarle."
        )
    return (
        "\n\nDecisioni già prese per questo progetto (valgono anche per il piano: riporta quelle "
        "che servono così come sono, codici compresi, e non contraddirle; se la richiesta dice "
        "altro, vale la richiesta):\n" + decisions
    )


def planning_messages(
    team: Team,
    request: str,
    workspace: Workspace | None,
    material: str = "",
    memory: str = "",
    revision: str = "",
    readme: str = "",
    decisions: str = "",
) -> list[ChatMessage]:
    where = f" sul progetto «{workspace.name}»" if workspace else ""
    system = "\n".join([
        f"Sei il coordinatore del team «{team.name}», che lavora{where}.",
        "Ricevi una richiesta e la dividi in compiti per gli agenti del team, in ordine logico:",
        "prima chi progetta o ragiona, poi chi implementa, infine chi rivede.",
        "Scegli gli agenti in base a cosa chiede la richiesta, anche tra quelli a riposo: "
        "errori e stack trace a chi fa debug, fonti e documentazione a chi cerca, build e "
        "dipendenze a chi fa DevOps, interfacce a chi fa design.",
        "Usa solo gli agenti davvero utili (anche uno solo) e al massimo "
        f"{MAX_TASKS} compiti. Ogni istruzione deve essere precisa e autosufficiente.",
        COPY_RULE,
        "Un compito di chi modifica tocca al massimo due file: se ne servono di più, dividilo in "
        "compiti in sequenza (\"after\" sul precedente), uno per file o coppia di file, anche "
        "allo stesso agente: i modelli piccoli riescono solo con contesti corti.",
        "Se la richiesta dice già cosa cambiare e dove (file, righe, punti precisi), non serve "
        "analisi né progettazione: un solo compito a chi modifica i file, con TUTTI i punti "
        "della richiesta, poi la revisione.",
        "",
        "Agenti disponibili:",
        roster(team, with_resting=True),
        "",
        "Per ogni compito indica in \"after\" i numeri (da 1) dei compiti precedenti di cui "
        "ha bisogno del risultato; [] se può partire subito. I compiti indipendenti lavorano in "
        "parallelo, quindi non aggiungere dipendenze inutili.",
        "",
        "Rispondi SOLO con un oggetto JSON, senza altro testo:",
        '{"notes": "come hai diviso il lavoro, in una frase",',
        ' "tasks": [{"agent": "<nome esatto>", "instruction": "<cosa deve fare>", '
        '"criteria": "<come si verifica che è fatto bene: test, comportamento atteso>", '
        '"after": [<numeri>]}]}',
        "",
        LANGUAGE_RULE,
    ])  # fmt: skip
    if memory:
        system += ("\n\nLavoro già fatto da questo team nelle ultime richieste (per non "
                   "ripeterlo e restare coerente):\n" + memory)  # fmt: skip
    system += decisions_note(decisions)
    user = request
    if readme and not NEW_FEATURE.match(request):
        user += (
            f"\n\nDal README del progetto (come deve comportarsi):\n{readme}\n\n"
            "Se la richiesta descrive un comportamento diverso da quello del README, di solito "
            "segnala un difetto: il compito è correggere il codice perché faccia ciò che dice il "
            "README. Se invece chiede apertamente di cambiare una regola, vale la richiesta. In "
            "istruzioni e criteri non aggiungere regole che né la richiesta né il README dicono. "
            "Quando la richiesta e il README si contraddicono, scrivi nell'istruzione solo la "
            "regola del README («da correggere: oggi succede X, deve succedere Y»), senza ripetere "
            "la frase della richiesta come se fosse una regola."
        )
        from app.services.team.prompts import ASKS_DOCS

        if not ASKS_DOCS.search(request):  # se no il piano salta anche il README richiesto
            user += " Il README è solo da leggere: nessun compito per aggiornarlo."
    if revision:  # l'utente ha chiesto di rifare il piano (piano da approvare)
        user += "\n\n" + revision
    if material:
        user += ("\n\nMateriale allegato (estratti; gli agenti ricevono il testo completo):\n"
                 + material)  # fmt: skip
    return [ChatMessage("system", system), ChatMessage("user", user + output_rule(request))]


# --- richieste precise ------------------------------------------------------------------------

FILE_REF = re.compile(
    r"(?<![\w/.-])([\w./-]+\.(?:php|js|jsx|ts|tsx|py|css|scss|html|vue|json|md|rb|go|rs|java|kt|sql))"
    r"(?::\d+(?:-\d+)?)?\b",
    re.I,
)
PRECISE_NOTE = (
    "Richiesta precisa (nomina {files}): niente analisi preliminare, chi modifica i file lavora "
    "subito su tutti i punti e la revisione controlla."
)
ALL_POINTS = (
    "\n\nLa richiesta è precisa: applica TUTTI i punti della richiesta originale (è all'inizio), "
    "nessuno escluso; se uno non si può fare, dillo nella consegna."
)


def mentioned_files(
    request: str, root: str | Path | None, known: list[str] | None = None
) -> list[str]:
    """File del workspace nominati nella richiesta (percorso o solo nome): la richiesta dice già
    dove lavorare. `known`: elenco dei file del workspace (se già letto)."""
    if root is None:
        return []
    names = list(dict.fromkeys(m.group(1).lstrip("./") for m in FILE_REF.finditer(request)))
    if not names:
        return []
    if known is None:
        from app.workspace import files

        known = files.list_files(root)
    by_name: dict[str, str] = {}
    for rel in known:
        by_name.setdefault(rel.rsplit("/", 1)[-1], rel)
    found = []
    for name in names:
        rel = name if name in known else by_name.get(name.rsplit("/", 1)[-1])
        if rel and rel not in found:
            found.append(rel)
    return found


def _edits(agent: TeamAgent) -> bool:
    return agent.can_edit or profile_of(agent.profile).edit


# L'istruzione chiede di rivedere, non di scrivere («Rivedi e correggi» è scrivere).
ASKS_REVIEW = re.compile(
    r"\W*(rivedi|rivedere|revisiona|ricontrolla|review)\b(?!\s+(e|ed|and)\s+"
    r"(corregg|sistem|modific|fix))",
    re.I,
)


def asks_review(task: PlannedTask) -> bool:
    """Un compito di revisione dato a chi può anche modificare (visto dal vivo: «Rivedi le
    modifiche…» a un programmatore, quindi niente controlli automatici né esito)."""
    return bool(task.depends_on) and ASKS_REVIEW.match(task.instruction) is not None


QUESTION = re.compile(
    r"\?\s*$|(?:^|[:.\n])\s*(?:come|perch[eé]|cosa|dove|quale|quali|quando|spiega|analizza|elenca|"
    r"descrivi|confronta|proponi|valuta|controlla|verifica|rivedi|leggi|mostra|riassumi|cerca)\b",
    re.I,
)


# «Scrivi le risposte nel file RISPOSTE.md»: anche se il resto sono domande, serve un file.
WRITES_FILE = re.compile(
    r"(?:^|[.:;,\n]\s*|\b(?:e|poi|and|then)\s+)(?:scrivi|scriver[ei]|scrivil[aeio]|salva|salval[aeio]|metti|mettil[aeio]|riporta|"
    r"crea|genera|write|save|put)\b[^\n?]{0,120}?"
    r"(?<![\w/.-])[\w./-]*\w\.(?:md|txt|csv|json|ya?ml|html|toml|xml|py|js|ts|tsx|jsx|css|php|sql|sh)\b",
    re.I,
)


def ensure_editor(
    planned: list[PlannedTask], team: Team, request: str, can_edit_files: bool
) -> list[PlannedTask]:
    """Una richiesta che descrive un difetto o un cambiamento deve arrivare a chi modifica i file:
    se il piano ha solo analisi (visto dal vivo: «chi resta 7 giorni non ha lo sconto» finita in
    una risposta di Leo, senza una riga di codice), si aggiunge il compito di chi scrive, dopo
    gli altri. Le domande e le richieste di analisi restano com'è."""
    if not can_edit_files or not planned or len(planned) >= MAX_TASKS:
        return planned
    wants_file = WRITES_FILE.search(request) is not None
    if QUESTION.search(request) and not wants_file:
        return planned
    if any(_edits(t.agent) for t in planned):
        return planned
    writer = next((a for a in seated(team) if _edits(a)), None)
    if writer is None:
        return planned
    section = next((s for s in team.sections if s.id == writer.section_id), None)
    if section is None:
        return planned
    instruction = (
        f"Richiesta: {request}\n\nLa richiesta vuole un file: crealo o modificalo con gli "
        "strumenti, usando il lavoro dei colleghi, nella forma chiesta e senza toccare altro."
        if wants_file
        else f"Richiesta: {request}\n\nUsa l'analisi dei colleghi e correggi il codice: proponi le "
        "modifiche ai file necessarie. Se i colleghi dicono che non c'è niente da cambiare, "
        "verifica tu nel codice che sia vero prima di rispondere."
    )
    return [*planned, PlannedTask(writer, section, instruction, tuple(range(len(planned))))]


def ensure_reviewer(
    planned: list[PlannedTask], team: Team, request: str, can_edit_files: bool
) -> list[PlannedTask]:
    """Chi modifica i file va sempre rivisto: senza revisione nessuno controlla il lavoro e uno
    sbaglio resta (misurato: richieste con il solo programmatore, che ha letto male la richiesta
    o ha risposto con domande, erano la maggior parte delle bocciate). Si aggiunge dopo chi
    scrive, con chi nel tavolo fa la revisione. Senza nessuno che revisioni, il piano resta."""
    if not can_edit_files or not planned or len(planned) >= MAX_TASKS:
        return planned
    editors = {i for i, t in enumerate(planned) if _edits(t.agent) and not asks_review(t)}
    if not editors:
        return planned
    if any(
        i not in editors and any(d in editors for d in t.depends_on) and not _edits(t.agent)
        for i, t in enumerate(planned)
    ):
        return planned  # c'è già chi rivede
    reviewer = next(
        (
            a
            for a in seated(team)
            if not _edits(a) and _section_name(team, a).strip().lower().startswith("revisione")
        ),
        None,
    )
    section = next((s for s in team.sections if reviewer and s.id == reviewer.section_id), None)
    if reviewer is None or section is None:
        return planned
    instruction = (
        f"Rivedi le modifiche appena proposte per la richiesta: {request}\n\nControlla che il "
        "comportamento richiesto sia davvero ottenuto. Se non è stata proposta nessuna modifica, "
        "è «DA CORREGGERE»."
    )
    return [*planned, PlannedTask(reviewer, section, instruction, tuple(sorted(editors)))]


def review_last(planned: list[PlannedTask]) -> list[PlannedTask]:
    """Chi rivede aspetta chi modifica i file, qualunque piano sia uscito: visto dal vivo, un
    revisore senza dipendenze ha letto il progetto prima che il codice esistesse, e il lavoro è
    risultato approvato. Un compito di analisi da cui chi scrive dipende resta al suo posto."""
    editors = {i for i, t in enumerate(planned) if _edits(t.agent) and not asks_review(t)}
    feeds: set[int] = set()  # compiti da cui, anche indirettamente, parte chi modifica
    pending = list(editors)
    while pending:
        for d in planned[pending.pop()].depends_on:
            if d not in feeds:
                feeds.add(d)
                pending.append(d)
    deps = {i: set(t.depends_on) for i, t in enumerate(planned)}
    for i, task in enumerate(planned):
        reviewer = not _edits(task.agent) and (
            ASKS_REVIEW.match(task.instruction) is not None
            or task.section.name.strip().lower().startswith("revisione")
        )
        if reviewer and i not in feeds:
            deps[i] |= editors
    if all(deps[i] == set(t.depends_on) for i, t in enumerate(planned)):
        return planned
    # Riordino: ogni compito dopo quelli da cui dipende, nel resto l'ordine del piano.
    order: list[int] = []
    while len(order) < len(planned):
        ready = next(
            (i for i in range(len(planned)) if i not in order and deps[i] <= set(order)), None
        )
        if ready is None:
            return planned  # dipendenze in cerchio: il piano resta com'è
        order.append(ready)
    place = {old: new for new, old in enumerate(order)}
    return [
        replace(planned[old], depends_on=tuple(sorted(place[d] for d in deps[old])))
        for old in order
    ]


def simplify_plan(tasks: list[PlannedTask]) -> list[PlannedTask]:
    """Piano per una richiesta precisa: via l'analisi preliminare (chi non modifica e non
    rivede), un compito solo per ogni agente che modifica, e ognuno su tutti i punti. Visto dal
    vivo: un'analisi che aggiunge invenzioni, tre compiti paralleli allo stesso agente, un punto
    della richiesta perso nell'istruzione. Senza nessuno che modifica, il piano resta com'è."""
    editors = {i for i, t in enumerate(tasks) if _edits(t.agent) and not asks_review(t)}
    if not editors:
        return tasks

    def reviews(i: int) -> bool:
        return any(d in editors for d in tasks[i].depends_on)

    # Ogni compito tenuto → posizione del compito in cui confluisce (lo stesso, o il primo
    # compito dello stesso agente che modifica).
    target: dict[int, int] = {}
    first_of: dict[uuid.UUID, int] = {}
    for i, task in enumerate(tasks):
        if i in editors:
            target[i] = first_of.setdefault(task.agent.id, i)
        elif reviews(i):
            target[i] = i
    kept = sorted({t for t in target.values()})
    position = {old: new for new, old in enumerate(kept)}
    merged: list[PlannedTask] = []
    for old in kept:
        group = [i for i, t in target.items() if t == old]
        task = tasks[old]
        depends = sorted({position[target[d]] for i in group for d in tasks[i].depends_on
                          if d in target and target[d] != old})  # fmt: skip
        instruction = "\n\n".join(dict.fromkeys(tasks[i].instruction for i in group))
        criteria = "\n".join(dict.fromkeys(tasks[i].criteria for i in group if tasks[i].criteria))
        if old in editors:
            instruction += ALL_POINTS
        merged.append(replace(task, instruction=instruction, depends_on=tuple(depends),
                              criteria=criteria))  # fmt: skip
    return merged


ONE_FILE = (
    "\n\nIn QUESTO compito lavora SOLO sul file `{file}`: applica i punti della richiesta che "
    "lo riguardano. Gli altri file ({others}) li tratta un altro compito, prima o dopo di te."
)
MAX_SPLIT_FILES = 4


def split_by_file(tasks: list[PlannedTask], files: list[str]) -> list[PlannedTask]:
    """Richiesta precisa su più file: il compito di chi modifica diventa una catena, un file per
    volta, nello stesso ordine in cui la richiesta li nomina. Un contesto corto e un solo file
    per compito fanno riuscire anche i modelli locali piccoli (visto dal vivo: bonsai su tre
    file rileggeva le stesse righe, poi la scrittura finiva su Claude). I compiti di revisione
    seguono l'ultimo della catena. Con più agenti che modificano, o troppi file, non si tocca."""
    editors = [i for i, t in enumerate(tasks) if _edits(t.agent) and not asks_review(t)]
    if len(editors) != 1 or not 2 <= len(files) <= MAX_SPLIT_FILES:
        return tasks
    at, extra = editors[0], len(files) - 1

    def moved(position: int) -> int:
        return position if position < at else position + extra

    original = tasks[at]
    chain = [
        replace(
            original,
            instruction=original.instruction
            + ONE_FILE.format(file=file, others=", ".join(f for f in files if f != file)),
            depends_on=original.depends_on if n == 0 else (at + n - 1,),
        )
        for n, file in enumerate(files)
    ]
    out = [replace(t, depends_on=tuple(moved(d) for d in t.depends_on)) for t in tasks[:at]]
    out += chain
    out += [replace(t, depends_on=tuple(moved(d) for d in t.depends_on)) for t in tasks[at + 1 :]]
    return out


# Prove in meno rispetto al migliore che si accettano pur di avere un piano più veloce.
COORDINATOR_MARGIN = 1


def coordinator_rung(ladder: list[Rung], scores: dict[str, dict] | None = None) -> Rung:
    """Coordinatore in Auto: il gradino locale (senza ragionamento) più veloce tra quelli quasi
    al livello del migliore nel benchmark delle modifiche; senza benchmark, l'ultimo locale (la
    scala sale verso i più capaci).
    Visto dal vivo: qwen3:8b perde punti della richiesta nelle istruzioni, mistral-small:24b no;
    e «l'ultimo locale» non regge se nella scala finisce un modello piccolo. Locale perché il
    consenso al cloud si chiede dopo il piano."""
    local = [r for r in ladder if not r.remote and r.think is not True]
    if not local:
        return ladder[0]
    scored = [(r, (scores or {}).get(r.model.removeprefix("@ollama/"))) for r in local]
    scored = [(r, s) for r, s in scored if s and s.get("passed")]
    if scored:
        # Il piano è un testo breve da scrivere, non una modifica: basta un modello quasi al
        # livello del migliore e conta la velocità (visto dal vivo: 27B 40 s, 9B 22 s, 24B 74 s
        # per lo stesso piano, e i minuti passano con l'utente che aspetta).
        best = max(s["passed"] for _, s in scored)
        near = [(r, s) for r, s in scored if s["passed"] >= best - COORDINATOR_MARGIN]
        return min(near, key=lambda item: (item[1]["seconds"], -item[1]["passed"]))[0]
    return local[-1]


def parse_plan(
    text: str, team: Team, request: str, with_resting: bool = False
) -> tuple[str, list[PlannedTask]]:
    """Piano dal JSON del coordinatore. Se il JSON manca o non nomina agenti validi, ogni
    sezione con agenti riceve la richiesta così com'è, in ordine."""
    notes, tasks = parse_plan_json(text, team, with_resting)
    if not tasks:
        notes = notes or "Piano non valido dal coordinatore: ogni sezione lavora sulla richiesta."
        for section in sorted(team.sections, key=lambda s: s.position):
            agent = next((a for a in seated(team) if a.section_id == section.id), None)
            if agent and len(tasks) < MAX_TASKS:
                tasks.append(PlannedTask(agent, section, request, tuple(range(len(tasks)))))
        return notes, tasks
    return notes, [
        replace(
            t,
            instruction=restore_names(t.instruction, request),
            criteria=restore_names(t.criteria, request),
        )
        for t in tasks
    ]


def parse_plan_json(
    text: str, team: Team, with_resting: bool = False
) -> tuple[str, list[PlannedTask]]:
    sections = {s.id: s for s in team.sections}
    pool = callable_agents(team) if with_resting else seated(team)
    by_name = {a.name.strip().lower(): a for a in pool if a.section_id in sections}
    notes, tasks = "", []
    match = re.search(r"\{.*\}", text, re.S)
    if match:
        try:
            data = json.loads(match.group(0))
        except json.JSONDecodeError:
            data = {}
        notes = str(data.get("notes") or "") if isinstance(data, dict) else ""
        raw_tasks = data.get("tasks") if isinstance(data, dict) else None
        # Numero nel JSON (da 1) → posizione nel piano, perché i compiti non validi si saltano.
        position_of: dict[int, int] = {}
        for number, raw in enumerate(raw_tasks if isinstance(raw_tasks, list) else [], 1):
            if not isinstance(raw, dict) or len(tasks) >= MAX_TASKS:
                continue
            agent = by_name.get(str(raw.get("agent") or "").strip().lower())
            instruction = str(raw.get("instruction") or "").strip()
            if not (agent and instruction):
                continue
            after = raw.get("after", raw.get("depends_on"))
            if isinstance(after, list):
                depends = sorted({position_of[n] for n in after
                                  if isinstance(n, int) and n in position_of})  # fmt: skip
            else:
                # Senza indicazioni: aspetta tutti i compiti precedenti (comportamento prudente).
                depends = list(range(len(tasks)))
            position_of[number] = len(tasks)
            tasks.append(
                PlannedTask(
                    agent,
                    sections[agent.section_id],
                    instruction,
                    tuple(depends),
                    criteria=str(raw.get("criteria") or "").strip()[:1000],
                )
            )
    return notes, tasks


CONTEXT_STEP = 4096
OUTPUT_ROOM = 4096


def context_for(messages: list[ChatMessage], limit: int | None) -> int:
    """Contesto per un testo del coordinatore (piano, sintesi): il prompt più lo spazio per la
    risposta, a multipli di 4096, entro il contesto del modello. Senza, Ollama usa il suo
    predefinito e una sintesi lunga si interrompe a metà (visto dal vivo)."""
    tokens = sum(len(m.content) for m in messages) // 3 + OUTPUT_ROOM
    size = max(8192, -(-tokens // CONTEXT_STEP) * CONTEXT_STEP)
    return min(size, limit) if limit else size


async def collect_text(
    provider: ModelProvider,
    model: str,
    messages: list[ChatMessage],
    think: bool | None,
    num_ctx: int | None = None,
    max_chars: int | None = None,
) -> str:
    """Il testo intero di una risposta. Oltre `max_chars` (ragionamento compreso) si ferma il
    modello e si alza `ProviderError`: sta girando a vuoto."""
    parts, written = [], 0
    # `aclosing`: fermandosi a metà la richiesta si chiude subito e la GPU si libera.
    async with aclosing(
        provider.chat_stream(model, messages, think=think, num_ctx=num_ctx)  # type: ignore[type-var]
    ) as events:
        async for event in events:
            if isinstance(event, TextDelta | ThinkingDelta):
                written += len(event.text)
            if isinstance(event, TextDelta):
                parts.append(event.text)
            if max_chars and written > max_chars:
                raise ProviderError(f"risposta troppo lunga (oltre {max_chars} caratteri)")
    return "".join(parts)


# Un piano è un JSON breve: oltre questa misura un modello locale sta girando a vuoto (visto dal
# vivo: 12.288 token e 4 minuti e mezzo senza un piano, e il lavoro chiuso in errore). Il più
# lungo dei primi 51 piani veri era di 5.800 caratteri.
PLAN_MAX_CHARS = 12_000


def coordinator_think(rung: Rung) -> bool | None:
    return False if "thinking" in rung.capabilities else None


def second_coordinator(ladder: list[Rung], first: Rung, scores: dict[str, dict] | None) -> Rung:
    """Chi riprova quando il primo coordinatore non ce la fa: un altro modello locale della
    scala (il consenso al cloud si chiede dopo il piano), altrimenti lo stesso."""
    others = [r for r in ladder if not r.remote and r.model != first.model]
    return coordinator_rung(others, scores) if others else first


async def write_plan(
    provider: ModelProvider,
    messages: list[ChatMessage],
    first: Rung,
    second: Callable[[], Rung],
) -> tuple[str, Rung, str]:
    """Testo del piano, chi l'ha scritto e, se il primo tentativo è fallito, la nota per
    l'utente. Un tentativo in più soltanto: se fallisce anche quello, l'errore sale."""

    async def ask(rung: Rung) -> str:
        return await collect_text(
            provider, rung.model, messages, coordinator_think(rung),
            context_for(messages, rung.context), None if rung.remote else PLAN_MAX_CHARS,
        )  # fmt: skip

    try:
        return await ask(first), first, ""
    except ProviderError as exc:
        log.warning("Piano di %s non riuscito: %s", first.model, exc)
        rung, reason = second(), str(exc)
    text = await ask(rung)
    who = "riprovando" if rung.model == first.model else f"da {rung.model}"
    return text, rung, f"(Piano di {first.model} non riuscito: {reason}. Rifatto {who}.)"
