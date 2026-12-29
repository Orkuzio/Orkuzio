"""Revisione del lavoro (ESITO: OK / DA CORREGGERE) e ripianificazione."""

import re
import uuid

from app.agents.language import output_rule
from app.agents.profiles import profile_of
from app.db.models import (
    Team,
    TeamAgent,
    TeamTask,
)
from app.llm.base import ChatMessage
from app.services.chat import (
    LANGUAGE_RULE,
)
from app.services.team.names import restore_names
from app.services.team.planning import (
    COPY_RULE,
    PlannedTask,
    asks_review,
    decisions_note,
    parse_plan_json,
    roster,
)

# --- revisione -------------------------------------------------------------------------------

MAX_REVIEW_ROUNDS = 2
VERDICT = re.compile(r"ESITO:\s*\**\s*(OK|DA CORREGGERE)\b\**\s*[—:\-]*\s*(.*)", re.I | re.S)
_REVIEW_VERDICT = (
    "Stai rivedendo il lavoro dei colleghi. Chiudi la risposta con una riga «ESITO: OK» se va "
    "bene, oppure «ESITO: DA CORREGGERE — <cosa correggere, in modo preciso>» se serve un "
    "altro giro: chi ha scritto il codice riceverà le tue indicazioni. "
    "«DA CORREGGERE» solo per un difetto bloccante: il comportamento chiesto non è ottenuto, il "
    "codice non compila o rompe qualcosa che funzionava, o tocca cose fuori dalla richiesta. "
    "Test nuovi mancanti (se l'utente non li ha chiesti), stile, nomi e migliorie non sono un "
    "motivo: dai OK e scrivili come suggerimenti. Nemmeno controlli o casi in più che la "
    "richiesta non chiede (es. validare il tipo di un argomento) lo sono. "
    "Confronta il codice con la richiesta originale, non con il compito né con i criteri, che "
    "possono averla capita male: nomi, parametri e tipi di errore devono essere quelli chiesti. "
    "Se il codice nuovo riceve oggetti del progetto, apri il file dove sono definiti e controlla "
    "che li usi per come sono: test che passano con dizionari o imitazioni al posto degli "
    "oggetti veri non provano niente. "
    "Una richiesta che descrive un comportamento («chi resta 7 giorni non ha lo sconto») di "
    "solito segnala un difetto: prima di dire che il codice è già giusto confrontala con README, "
    "documentazione e test del progetto, e cita la riga che lo prova. "
)
_REVIEW_SCOPE = (
    " Controlla anche l'ambito: le modifiche devono toccare solo ciò che la richiesta chiede. "
    "Altri difetti corretti per conto proprio, file non pertinenti o documentazione cambiata "
    "per adattarla al codice sono un «DA CORREGGERE»: indica di toglierli."
)
_NOT_RUN = (
    "un test non eseguito perché nessuno poteva lanciarlo non è un motivo per «DA CORREGGERE»: "
    "se il codice è giusto dai OK e scrivi «Test non eseguiti: lanciarli dopo aver applicato le "
    "modifiche», senza dire che passano. Un test eseguito e fallito resta un motivo."
)
REVIEW_RULE = (
    _REVIEW_VERDICT + "Basati sui comandi eseguiti davvero (exit code e output): test falliti "
    "non sono un OK; se puoi usare run_command, lancia tu i test sulle modifiche proposte prima "
    "di decidere. Se il comando non è disponibile o non viene approvato, "
    + _NOT_RUN
    + _REVIEW_SCOPE
)
# Chi non ha run_command: chiedergli le prove eseguite porta solo a bocciature senza uscita
# (visto nel benchmark: codice giusto in 10 casi su 12, approvato in 3).
REVIEW_RULE_NO_COMMANDS = (
    _REVIEW_VERDICT
    + "Non puoi eseguire comandi: giudica leggendo il diff e il codice. "
    + _NOT_RUN[0].upper()
    + _NOT_RUN[1:]
    + _REVIEW_SCOPE
)


def edits(agent: TeamAgent) -> bool:
    """L'agente modifica file: per permesso o per profilo (Coding)."""
    return agent.can_edit or profile_of(agent.profile).edit


def is_review(index: int, planned: list[PlannedTask]) -> bool:
    """Rivede chi dipende da qualcuno che modifica file, e non li modifica oppure ha un compito
    che chiede di rivedere."""
    task = planned[index]
    if edits(task.agent) and not asks_review(task):
        return False
    return any(edits(planned[d].agent) for d in task.depends_on)


def review_verdict(output: str) -> tuple[bool, str] | None:
    """(va bene?, indicazioni) dall'ultima riga ESITO, se c'è."""
    matches = list(VERDICT.finditer(output))
    if not matches:
        return None
    last = matches[-1]
    # Il modello scrive spesso in markdown: niente asterischi o trattini rimasti attorno.
    return last.group(1).upper() == "OK", last.group(2).strip().strip("*_ ").strip()[:2000]


def review_round(index: int, planned: list[PlannedTask], feedback: str) -> list[PlannedTask]:
    """Un giro di correzioni: chi ha modificato i file corregge, poi la revisione ricontrolla.
    Le posizioni dei nuovi compiti partono da len(planned)."""
    review = planned[index]
    fixes = [
        PlannedTask(
            planned[d].agent,
            planned[d].section,
            f"{planned[d].origin or planned[d].instruction}\n\nCorrezioni richieste da "
            f"{review.agent.name}:\n{feedback}\n\nCorreggi il tuo lavoro e spiega cosa hai "
            "cambiato (le modifiche ai file che hai già proposto le vedi quando li rileggi).",
            (d, index),
            origin=planned[d].origin or planned[d].instruction,
            round=review.round + 1,
            criteria=planned[d].criteria,
        )  # fmt: skip
        for d in review.depends_on
        if edits(planned[d].agent)
    ]
    first = len(planned)
    recheck = PlannedTask(
        review.agent, review.section,
        f"{review.origin or review.instruction}\n\nRicontrolla le correzioni appena fatte.",
        tuple(range(first, first + len(fixes))), origin=review.origin or review.instruction,
        round=review.round + 1, criteria=review.criteria,
    )  # fmt: skip
    return [*fixes, recheck]


# --- ripianificazione --------------------------------------------------------------------

MAX_EXTRA_TASKS = 3
REPLAN_OUTPUT_CHARS = 1_200


def _ends(text: str, limit: int) -> str:
    """Inizio e fine di un testo lungo: il verdetto e la consegna stanno in fondo."""
    text = text.strip()
    if len(text) <= limit:
        return text
    head = limit // 3
    return f"{text[:head]}\n[…]\n{text[head - limit :]}"


def replan_messages(
    team: Team,
    request: str,
    done: list[TeamTask],
    exclude: frozenset[uuid.UUID] = frozenset(),
    decisions: str = "",
) -> list[ChatMessage]:
    system = "\n".join([
        f"Sei il coordinatore del team «{team.name}». Alcuni compiti non sono riusciti. "
        "Guarda i risultati e decidi se servono altri compiti per completare la richiesta "
        f"(al massimo {MAX_EXTRA_TASKS}); se il lavoro basta così, non aggiungerne.",
        COPY_RULE,
        "",
        "Agenti disponibili:",
        roster(team, exclude),
        "",
        "Rispondi SOLO con un oggetto JSON, senza altro testo:",
        '{"notes": "cosa cambi nel piano, in una frase", '
        '"tasks": [{"agent": "<nome esatto>", "instruction": "<cosa deve fare>"}]}',
        "",
        LANGUAGE_RULE,
    ]) + decisions_note(decisions)  # fmt: skip
    lines = [f"Richiesta:\n{request}", "\nRisultati finora:"]
    for t in done:
        output = _ends(t.output or "", REPLAN_OUTPUT_CHARS) or "(nessun risultato)"
        lines.append(f"\n### {t.agent_name} [{t.status}]\n{output}")
    text = "\n".join(lines) + output_rule(request)
    return [ChatMessage("system", system), ChatMessage("user", text)]


def parse_extra_tasks(
    text: str,
    team: Team,
    previous: int,
    exclude: frozenset[uuid.UUID] = frozenset(),
    request: str = "",
) -> tuple[str, list[PlannedTask]]:
    """Compiti in più dal JSON del coordinatore: vedono il lavoro di tutti i precedenti.
    Gli agenti esclusi (es. solo cloud con il cloud negato) non ricevono compiti."""
    notes, tasks = parse_plan_json(text, team)
    usable = [t for t in tasks if t.agent.id not in exclude]
    extra = [
        PlannedTask(
            t.agent, t.section, restore_names(t.instruction, request), tuple(range(previous))
        )
        for t in usable[:MAX_EXTRA_TASKS]
    ]
    return notes, extra
