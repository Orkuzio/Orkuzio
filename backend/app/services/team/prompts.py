"""Istruzioni per i compiti, per il riassunto finale ed eventi verso l'interfaccia."""

import re
import uuid
from pathlib import Path
from typing import Any

from fastapi.sse import ServerSentEvent

from app.agents.language import output_rule, written_in
from app.agents.profiles import profile_of
from app.db.models import (
    Team,
    TeamAgent,
    TeamSection,
    TeamTask,
)
from app.orchestration.handoff import HANDOFF_RULE, handoff_text
from app.runtime.capabilities import edits
from app.services.chat import (
    LANGUAGE_RULE,
)
from app.services.team.names import SIGNATURE, buried_functions_warning, requested_names
from app.services.team.planning import FILE_REF, PlannedTask
from app.services.team.review import REVIEW_RULE, REVIEW_RULE_NO_COMMANDS
from app.services.team.setup import PREVIOUS_OUTPUT_CHARS
from app.workspace.files import list_files

# --- esecuzione ---------------------------------------------------------------------------

EDIT_RULE = (
    "Per cambiare i file usa gli strumenti propose_edit o create_file: una modifica descritta "
    "solo nel testo non esiste e l'utente non la può approvare. Per togliere una modifica già "
    "proposta che è di troppo o sbagliata usa withdraw_edit. Non scrivere di aver modificato "
    "un file se non hai chiamato lo strumento; se non proponi modifiche, dillo nella consegna. "
    "Fai solo ciò che la richiesta chiede: un altro difetto che incontri non lo correggi, lo "
    "segnali nella consegna. Il README e la documentazione dicono come il progetto deve "
    "comportarsi: se la richiesta lamenta un comportamento diverso dalla documentazione, il "
    "difetto è nel codice e si corregge il codice; la documentazione non si cambia per farla "
    "combaciare con il codice, a meno che la richiesta lo chieda."
)
# Visto dal vivo: tre moduli scritti per dizionari mentre il progetto usa classi, con test che
# passavano perché usavano gli stessi dizionari inventati.
REAL_TYPES_RULE = (
    "Se il codice nuovo riceve o usa oggetti del progetto, leggi prima il file dove sono definiti "
    "e usa le classi e i campi veri; anche nei test crea gli oggetti veri, non dizionari o "
    "imitazioni. Nomi, parametri e tipi di errore sono quelli della richiesta originale, lettera "
    "per lettera: se il tuo compito dice altro, vale la richiesta."
)
# Ultima riga del prompt di chi lavora su un workspace: senza, alcuni modelli (visto con
# mistral-small:24b, 0 chiamate su 4) scrivono un piano invece di usare gli strumenti; con questa
# riga in fondo, 2 su 2.
ACT_RULE = (
    "Inizia subito chiamando uno strumento (read_file, search o list_dir): non descrivere cosa "
    "farai, fallo. Scrivi la risposta e la consegna solo dopo aver lavorato con gli strumenti."
)


DOC_PATH = re.compile(r"(?:^|/)(?:readme[^/]*|docs?/.+|[^/]+\.md)$", re.I)
ASKS_DOCS = re.compile(r"readme|document|\bdocs?\b|\.md\b|changelog", re.I)
PRODUCED_PATH = re.compile(r"^--- (\S+) \(", re.M)


def docs_warning(request: str, produced: list[str]) -> str:
    """Avviso per chi rivede: un compito ha cambiato la documentazione e la richiesta non lo
    chiedeva (di solito per far combaciare le regole con un codice difettoso)."""
    if ASKS_DOCS.search(request):
        return ""
    docs = sorted(
        {m for text in produced for m in PRODUCED_PATH.findall(text) if DOC_PATH.search(m)}
    )
    if not docs:
        return ""
    return (
        f"ATTENZIONE: questo compito ha modificato {', '.join(docs)} ma la richiesta non parla di "
        "documentazione. Se la modifica cambia una regola per adattarla al codice, è un errore: "
        "chiedi di ripristinarla e di correggere il codice."
    )


def rewritten_tests_warning(paths: list[str]) -> str:
    """Avviso per chi rivede: il lavoro ha cambiato test che c'erano già. I criteri di
    accettazione li scrive il coordinatore, che può aver capito male la richiesta."""
    if not paths:
        return ""
    return (
        f"\nATTENZIONE: questo lavoro ha riscritto controlli che c'erano già in {', '.join(paths)} "
        "e la richiesta non parla di test. Che ora le prove passino non dimostra niente: leggi il "
        "README e confronta il comportamento di prima, quello del README e quello nuovo. Contano "
        "la richiesta originale e il README, non i criteri di accettazione scritti dal "
        "coordinatore, che può aver frainteso. Se il codice nuovo contraddice il README, o cambia "
        "casi di cui la richiesta non parla, è DA CORREGGERE: di' qual è la regola giusta e quali "
        "controlli ripristinare."
    )


def missing_names(request: str, overlay: dict[str, str] | None) -> list[str]:
    """Nomi della richiesta assenti da tutti i file modificati: un fatto per chi rivede (visto dal
    vivo: approvati un ValueError al posto dell'errore chiesto e un parametro con un altro nome)."""
    if not overlay:
        return []
    written = "\n".join(overlay.values())
    return [n for n in requested_names(request) if not re.search(rf"\b{re.escape(n)}\b", written)]


def missing_names_warning(names: list[str]) -> str:
    if not names:
        return ""
    return (
        f"\nATTENZIONE: la richiesta nomina {', '.join(names[:12])}, ma nei file modificati non "
        "compare. Se è un nome, un parametro o un tipo di errore che il lavoro doveva usare, è DA "
        "CORREGGERE, anche se i test passano: di' quale nome va usato e dove."
    )


def guessed_files_note(request: str, instruction: str, review: bool) -> str:
    """I file che il coordinatore nomina e la richiesta no: un'ipotesi, perché non ha letto il
    codice (visto dal vivo: «modifica solo scorte.py», e il difetto era in ordini.py)."""
    asked = {m.group(1).rsplit("/", 1)[-1].lower() for m in FILE_REF.finditer(request)}
    guessed = [
        name
        for name in dict.fromkeys(m.group(1) for m in FILE_REF.finditer(instruction))
        if (base := name.rsplit("/", 1)[-1].lower()) not in asked
        and not base.endswith(".md")
        and "test" not in base
    ]
    if not guessed:
        return ""
    note = (
        f"\nIl compito nomina {', '.join(guessed[:5])}, che la richiesta non nomina: è un'ipotesi "
        "del coordinatore, che non ha letto il codice, anche dove scrive «solo». "
    )
    if review:
        return note + "Una correzione in un altro file, se è lì la causa, va bene."
    return note + (
        "Cerca la causa seguendo il codice da dove parte il comportamento descritto e correggi "
        "dov'è davvero, anche in un altro file: la correzione deve avere effetto su quello che "
        "chiama l'utente, non restare in una funzione che nessuno usa."
    )


_CLASS = re.compile(r"^\s*(?:export\s+)?(?:abstract\s+|final\s+)?class\s+([A-Z]\w*)", re.M)
_CLASS_FILES = (".py", ".ts", ".tsx", ".js", ".php", ".java", ".kt", ".cs", ".dart")
_CLASS_SCAN_FILES = 3_000  # progetti enormi: meglio nessun avviso che un'attesa


def ignored_classes(request: str, root: str, overlay: dict[str, str] | None) -> list[str]:
    """Parametri chiesti che hanno il nome di una classe del progetto, mai nominata nei file
    modificati: «scorte → Scorte (magazzino/scorte.py)». Fatto per chi revisiona, non un verdetto
    (visto dal vivo: codice e test scritti per un dizionario, prove verdi, revisione approvata)."""
    params = {
        p.strip().lower().replace("_", "")
        for match in SIGNATURE.finditer(request)
        for p in match.group(2).split(",")
    } - {""}
    if not overlay or not params:
        return []
    written = "\n".join(overlay.values())
    found: dict[str, str] = {}
    sources = [f for f in list_files(root) if f.endswith(_CLASS_FILES) and f not in overlay]
    for rel in sources[:_CLASS_SCAN_FILES]:
        try:
            text = (Path(root) / rel).read_text(errors="ignore")
        except OSError:
            continue
        for name in _CLASS.findall(text):
            if name.lower() in params and not re.search(rf"\b{name}\b", written):
                found.setdefault(name, f"{name} ({rel})")
    return list(found.values())


def ignored_classes_warning(classes: list[str]) -> str:
    if not classes:
        return ""
    return (
        f"\nATTENZIONE: nel progetto c'è {', '.join(classes[:6])}, con lo stesso nome di un "
        "parametro chiesto, ma né il codice né i test modificati lo nominano. Apri quel file: se "
        "il codice nuovo tratta il parametro come un dizionario o una lista invece che come "
        "quell'oggetto, è DA CORREGGERE, anche se i test passano."
    )


def task_prompt(
    request: str,
    task: PlannedTask,
    previous: list[TeamTask],
    material: str = "",
    *,
    review: bool = False,
    commands_run: dict[uuid.UUID, list[str]] | None = None,
    resume: str = "",
    artifacts: dict[uuid.UUID, list[str]] | None = None,
    rewritten: list[str] | None = None,
    absent: list[str] | None = None,
    ignored: list[str] | None = None,
    buried: list[str] | None = None,
    act: bool = False,
) -> str:
    """`commands_run`: per conversazione di un collega, i comandi eseguiti davvero con il loro
    esito (fatti, non il racconto del collega: chi rivede non deve fidarsi sulla parola)."""
    lines = [f"Richiesta originale al team:\n{request}"]
    if material:
        lines.append(f"\nMateriale fornito al tavolo (vale per tutto il team):\n{material}")
    if previous and review:
        # Revisione indipendente (Q4): obiettivo, criteri, consegna, diff e artifact, comandi
        # eseguiti davvero. Niente racconto dell'autore: è proprio ciò che non deve convincere.
        lines.append("\nDa rivedere (solo fatti: il racconto degli autori non ti viene dato):")
        for done in previous:
            lines.append(f"\n### {done.agent_name} ({done.section_name})")
            lines.append(f"Obiettivo del compito:\n{done.instruction}")
            lines.append(
                f"Criteri di accettazione:\n{done.criteria or '(non indicati: usa la richiesta)'}"
            )
            lines.append(handoff_text(done.handoff) if done.handoff
                         else "Consegna: (nessuna consegna strutturata)")  # fmt: skip
            produced = (artifacts or {}).get(done.conversation_id) if done.conversation_id else None
            lines.append("Diff e file prodotti:\n" + "\n".join(produced) if produced
                         else "Diff e file prodotti: nessuno")  # fmt: skip
            if warning := docs_warning(request, produced or []):
                lines.append(warning)
            ran = (commands_run or {}).get(done.conversation_id) if done.conversation_id else None
            lines.append("Comandi eseguiti davvero (esito reale):\n" + "\n".join(ran) if ran
                         else "Comandi eseguiti davvero: nessuno")  # fmt: skip
        if warning := rewritten_tests_warning(rewritten or []):
            lines.append(warning)
        if warning := missing_names_warning(absent or []):
            lines.append(warning)
        if warning := ignored_classes_warning(ignored or []):
            lines.append(warning)
        if warning := buried_functions_warning(buried or []):
            lines.append(warning)
    elif previous:
        lines.append("\nLavoro già fatto dai colleghi:")
        for done in previous:
            output = done.output.strip() or "(nessun risultato)"
            lines.append(f"\n### {done.agent_name} ({done.section_name})")
            if done.handoff:
                # Prima la consegna strutturata (cosa è stato fatto, su quali file, con quali
                # verifiche), poi il racconto, più corto.
                lines.append(handoff_text(done.handoff))
                cap = PREVIOUS_OUTPUT_CHARS // 2
                if len(output) > cap:
                    output = output[:cap] + "\n[… troncato]"
                lines.append(f"Racconto:\n{output}")
            else:
                if len(output) > PREVIOUS_OUTPUT_CHARS:
                    output = output[:PREVIOUS_OUTPUT_CHARS] + "\n[… troncato]"
                lines.append(output)
            ran = (commands_run or {}).get(done.conversation_id) if done.conversation_id else None
            if ran:
                lines.append("Comandi eseguiti davvero (esito reale):\n" + "\n".join(ran))
    lines.append(f"\nIl tuo compito:\n{task.instruction}")
    if task.criteria and not review:
        lines.append(f"\nCriteri di accettazione (chi rivede li controllerà):\n{task.criteria}")
    if resume:
        lines.append(f"\n{resume}")
    if note := guessed_files_note(request, task.origin or task.instruction, review):
        lines.append(note)
    if not review and task.agent is not None and edits(task.agent.profile, task.agent.can_edit):
        lines.append(f"\n{EDIT_RULE}\n{REAL_TYPES_RULE}")
    if review:
        runs = task.agent is None or profile_of(task.agent.profile).commands
        lines.append(f"\n{REVIEW_RULE if runs else REVIEW_RULE_NO_COMMANDS}")
    else:
        lines.append(f"\n{HANDOFF_RULE}")
    if rule := output_rule(request):
        lines.append(rule.lstrip("\n"))
    if act:
        lines.append(f"\n{ACT_RULE}")
    return "\n".join(lines)


def summary_system(team: Team) -> str:
    return "\n".join(
        [
            f"Sei il coordinatore del team «{team.name}». I colleghi hanno lavorato sulla "
            "richiesta: scrivi la risposta finale per l'utente, chiara e completa, usando "
            "i loro risultati. Le modifiche ai file esistono solo se compaiono in «Modifiche "
            "proposte davvero»: vanno approvate con «Applica» nel pannello «Modifiche», "
            "nell'ordine in cui sono state proposte. Se un agente racconta modifiche che non "
            "compaiono lì, di' chiaramente che non sono state fatte. Il giudizio della "
            "revisione finale vale più del racconto degli autori: se dice che qualcosa manca o "
            "è sbagliato, non elencarlo tra le cose fatte. Non scrivere «verificato» se l'esito "
            "della verifica non è «verificato: le prove passano»; le verifiche «dichiarate ma "
            "non eseguite» non sono avvenute. Non inventare lavoro non fatto.",
            "",
            LANGUAGE_RULE,
        ]
    )


SUMMARY_LABELS = [
    (r"^Richiesta dell'utente:", "User's request:"),
    (r"^Risultati del team:", "Team results:"),
    (r"^(### .+) \(Progettazione\)", r"\1 (Design)"),
    (r"^(### .+) \(Ragionamento\)", r"\1 (Reasoning)"),
    (r"^(### .+) \(Codice\)", r"\1 (Code)"),
    (r"^(### .+) \(Revisione\)", r"\1 (Review)"),
    (r"^(### .+) \(Ricerca e operazioni\)", r"\1 (Research and operations)"),
    (r"^Modifiche proposte davvero: nessuna$", "Changes really proposed: none"),
    (r"^Modifiche proposte davvero:", "Changes really proposed:"),
    (r"^Estratto dei diff \(fatti: descrivi questi\):", "Diff excerpt (facts: describe these):"),
    (r"\(da approvare\)", "(to approve)"),
    (r"→ uscita (\d+)", r"→ exit \1"),
    (r"^(#+\s*)Consegna\b", r"\1Handoff"),
    (r"^([\s*-]*)Fatto(\**\s*:)", r"\1Done\2"),
    (r"^([\s*-]*)File(\**\s*:)", r"\1Files\2"),
    (r"^([\s*-]*)Verifiche(\**\s*:)", r"\1Checks\2"),
    (r"^([\s*-]*)Da fare(\**\s*:)", r"\1To do\2"),
    (r"\bESITO(:\s*\**\s*)DA CORREGGERE\b", r"OUTCOME\1TO FIX"),
    (r"\bESITO(:\s*\**\s*)OK\b", r"OUTCOME\1OK"),
]
SUMMARY_OUTPUT_CHARS = 6_000
SUMMARY_DIFF_CHARS = 4_000
SUMMARY_TOTAL_CHARS = 30_000


def summary_prompt(
    request: str,
    finished: list[TeamTask],
    proposed: dict[str, list[str]] | None = None,
    diffs: dict[str, str] | None = None,
    user_text: str | None = None,
) -> str:
    """Risultati per la sintesi, con un tetto: con molti compiti il contesto del coordinatore
    non basterebbe. Ogni giro di revisione conta solo nell'ultima versione per agente.
    `proposed`: per agente, le modifiche registrate davvero (fatti, non il racconto).
    `user_text`: le parole dell'utente, per la lingua (`request` porta anche note in italiano)."""
    lines = [f"Richiesta dell'utente:\n{request}", "\nRisultati del team:"]
    budget = SUMMARY_TOTAL_CHARS
    latest: dict[str, TeamTask] = {}
    for done in finished:
        latest[done.agent_name] = done
    for done in latest.values():
        output = done.output.strip() or "(nessun risultato)"
        cap = max(0, min(SUMMARY_OUTPUT_CHARS, budget))
        if len(output) > cap:
            output = output[:cap] + "\n[… troncato]"
        budget -= len(output)
        state = "" if done.status == "done" else f" [{done.status}]"
        lines.append(f"\n### {done.agent_name} ({done.section_name}){state}\n{output}")
        if proposed is not None:
            files = proposed.get(done.agent_name)
            lines.append(
                "Modifiche proposte davvero: " + (", ".join(files) if files else "nessuna")
            )
            if diffs and diffs.get(done.agent_name):
                excerpt = diffs[done.agent_name][:SUMMARY_DIFF_CHARS]
                lines.append(
                    f"Estratto dei diff (fatti: descrivi questi):\n```diff\n{excerpt}\n```"
                )
    lines.append("\nScrivi la risposta finale per l'utente.")
    text = "\n".join(lines)
    user_text = user_text or request
    if not written_in(user_text):
        return text
    # Il modello ricopia le etichette che legge: qui non le cerca più nessuno, quindi in inglese.
    for italian, english in SUMMARY_LABELS:
        text = re.sub(italian, english, text, flags=re.M)
    return text + output_rule(user_text, fixed_words=False)


def agent_header(
    agent: TeamAgent,
    section: TeamSection,
    team: Team,
    request: str | None = None,
    offered: set[str] | None = None,
) -> str:
    """Chi è l'agente; con `request` le skill sono solo quelle utili al compito."""
    persona = f" {agent.persona}" if agent.persona else ""
    profile = profile_of(agent.profile, request, offered).instructions
    return (
        f"Sei {agent.name}, del team «{team.name}», nella sezione «{section.name}»: "
        f"{section.description}.{persona} Lavori su un compito assegnato dal coordinatore: "
        "fai solo la tua parte, in modo completo, e chiudi con un risultato chiaro."
        + (f"\n{profile}" if profile else "")
    )


def _event(name: str, **data: Any) -> ServerSentEvent:
    return ServerSentEvent(event=name, data=data)


def _task_info(task_id: uuid.UUID, task: PlannedTask) -> dict[str, Any]:
    return {"id": str(task_id), "agent_id": str(task.agent.id), "agent": task.agent.name,
            "section": task.section.name, "instruction": task.instruction,
            "depends_on": list(task.depends_on), "round": task.round,
            "criteria": task.criteria}  # fmt: skip
