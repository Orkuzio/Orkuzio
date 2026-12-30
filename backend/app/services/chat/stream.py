"""Streaming della risposta: agent loop, scalata Auto, eventi SSE."""

import asyncio
import json
import logging
import re
import time
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass, field, replace
from typing import Any

from fastapi.sse import ServerSentEvent
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agents.auto import EscalationMonitor, Rung
from app.agents.routing import (
    clean_handoff,
    compact_for_context,
    estimate_tokens,
    fits,
    needed_context,
    num_ctx_for,
    rung_key,
)
from app.agents.text_tool_calls import extract_text_tool_calls
from app.api.schemas import ProposalOut
from app.db.models import EditProposal
from app.indexer.service import get_indexer
from app.llm.base import (
    ChatMessage,
    ModelProvider,
    ProviderError,
    TextDelta,
    ThinkingDelta,
    ToolCall,
    ToolCallDelta,
    Usage,
)
from app.memory.service import get_memory
from app.runtime import checkpoint, model_health
from app.runtime.limits import Exceeded, check_execution
from app.runtime.runaway import CHECK_EVERY_CHARS, repeating
from app.services.chat import summary
from app.services.chat.auto_apply import deliver
from app.services.chat.final_check import FinalCheck
from app.services.chat.images import _generate_images
from app.services.chat.judge import GoalCheck, step_price
from app.services.chat.persistence import STAT_KEYS, _assistant_row, _hardware, _save_message
from app.services.chat.prepare import PreparedChat
from app.services.chat.prompts import TOOL_NAMES, TOOL_PREVIEW_CHARS
from app.services.chat.tools import (
    _answer_check,
    _execute_tool,
    duplicate_read,
    offered_tools,
    repeated_failure,
)
from app.services.proposals import reject_proposal
from app.tools.base import ToolResult

log = logging.getLogger(__name__)


class RunawayAnswer(Exception):
    """La risposta gira a vuoto (si ripete): si ferma mentre il modello scrive."""


# Quota del contesto usabile dalla conversazione stimata (la stima in caratteri sbaglia di
# qualche punto: visto dal vivo, 57.226 stimati contro 60.740 veri).
CONTEXT_MARGIN = 0.9
GOAL_TIME = 0.85  # quota del tempo oltre cui il giudice smette: il resto serve a chiudere


async def _already_failed(text: str) -> tuple[ToolResult, None]:
    """La stessa chiamata è già fallita: resta un errore (conta per «errori di fila», il
    modello è bloccato), con il promemoria invece di un nuovo tentativo."""
    return ToolResult(text, {"repeated": True}, is_error=True), None  # for_model: «ERRORE: …»


async def _already_read(text: str) -> tuple[ToolResult, None]:
    """Risultato di una lettura ripetuta: nessun accesso al file, nessun contenuto rimandato."""
    return ToolResult(text, {"repeated": True}), None


IDLE_NUDGE = 4  # passi senza niente di nuovo prima del richiamo a chiudere
IDLE_FORCE = 6  # ... e prima di chiamare il modello senza strumenti
CLOSE_NUDGE = (
    "Negli ultimi passi non hai trovato niente di nuovo. Smetti di leggere e cercare: scrivi "
    "ora la risposta (e, se lavori a un compito del tavolo, la consegna) con quello che hai già "
    "letto. Se ti serve proporre modifiche, fallo adesso con gli strumenti di modifica (restano "
    "disponibili solo quelli)."
)
# Passi, tempo o token finiti: chi stava andando avanti non deve sentirsi dire che girava a vuoto.
BUDGET_NUDGE = (
    "Hai quasi finito i passi o il tempo a disposizione: non puoi più leggere, cercare o lanciare "
    "comandi. Se manca qualche modifica proponila adesso con gli strumenti di modifica (restano "
    "disponibili solo quelli), poi scrivi la risposta (e, se lavori a un compito del tavolo, la "
    "consegna) dicendo anche che cosa resta da fare o da provare."
)
# Quota del tempo oltre cui si chiede di chiudere: il resto serve a scrivere la risposta. Visto dal
# vivo: codice pronto e giusto, altre misure fino al ventesimo minuto e poi solo «Budget esaurito».
CLOSING_TIME = 0.8
STOPPED = (
    "**Mi sono fermato prima di finire.** {reason}. Il lavoro può essere incompleto.\n\n"
    "Modifiche proposte finora, da rivedere: {files}.{tests}\n\n"
    "Per andare avanti scrivi «continua»."
)
# Testo corto insieme a una chiamata rifiutata: è un annuncio, non la risposta. Visto dal vivo:
# «Rileggo per l'ultima volta i file» consegnato come risposta finale.
ANNOUNCEMENT_CHARS = 300
CLOSE_ONLY = (
    "Ora non puoi più leggere né cercare: hai già letto abbastanza. Se il compito chiede "
    "modifiche, proponile adesso con propose_edit o create_file; altrimenti scrivi la risposta "
    "finale con quello che hai."
)
# Ollama ferma un modello che ripete gli stessi token: lo stesso modello riprova una volta con
# un richiamo, prima di salire di gradino (visto dal vivo: bonsai rileggeva le stesse righe e il
# lavoro di scrittura finiva su Claude).
REPEAT_LIMIT = re.compile(r"token repeat limit", re.I)
REPEAT_NUDGE = (
    "La tua ultima risposta si è ripetuta ed è stata interrotta. Non rileggere né cercare di "
    "nuovo quello che hai già letto: usa i risultati che hai e passa a proporre le modifiche "
    "(propose_edit o create_file), oppure scrivi la risposta finale."
)
# Il tetto per risposta raggiunto: di quel passo non resta niente. Senza un richiamo il giro dopo
# ricominciava uguale (misurato: tre giri su tre persi così, 25 minuti senza un file).
LENGTH_LIMIT = re.compile(r"superato il tetto per risposta", re.I)
LENGTH_NUDGE = (
    "La tua ultima risposta era troppo lunga ed è stata interrotta: non ne è arrivato niente, "
    "nemmeno le chiamate agli strumenti. Procedi a pezzi piccoli: ragiona poche righe, poi chiama "
    "subito uno strumento, un solo file per chiamata e con il minimo che serve. Se un file è "
    "lungo, crealo con la prima parte e aggiungi il resto con propose_edit."
)
# Errori con gli strumenti e nessun modello più capace a cui passare: fermarsi butta via il lavoro
# (misurato: due volte su due per una chiamata senza «path» o una modifica a vuoto).
TOOL_ERRORS = re.compile(r"errori di strumento di fila|modifiche non riuscite")
TOOL_ERRORS_NUDGE = (
    "Le ultime chiamate agli strumenti sono fallite. Rileggi i messaggi di errore e correggi la "
    "chiamata: un solo strumento per volta, con tutti i parametri obbligatori (per create_file: "
    "path e content). Se un file è già proposto, leggilo e cambialo con propose_edit. Poi "
    "completa quello che manca del compito."
)
CHECK_FAILURES = 3  # lo stesso controllo fallito tante volte: fermarsi e dirlo
CHECK_NUDGE = (
    "Il controllo «{command}» fallisce ancora dopo le tue modifiche: fermati. Non proporre altri "
    "tentativi sullo stesso punto: scrivi la consegna dicendo cosa non va (l'errore esatto) e "
    "cosa hai già provato, così chi rivede o un modello più capace può riprendere da lì."
)
STUCK_REASONS = ("ricerche di fila", "ripete la stessa chiamata")


EDITING_TOOLS = ("propose_edit", "create_file", "propose_patch", "withdraw_edit")


def _tool_name(tool: dict[str, object]) -> str:
    function = tool.get("function")
    return str(function.get("name")) if isinstance(function, dict) else ""


def skipped_rung(prepared: PreparedChat, rung: Rung, rung_index: int, steps: int) -> Any:
    """Il gradino in errore poco fa si salta, tranne l'ultimo."""
    if prepared.auto and rung_index + 1 < len(prepared.ladder) and steps == 0:
        return model_health.blocked(rung.model)
    return None


# Un caricamento del modello da almeno 2 s è un ricarico vero (sotto, è rumore di misura).
RELOAD_MS = 2000


@dataclass
class Progress:
    """Si ferma chi non fa progressi, non chi fa tanti passi (per gradino della scala)."""

    seen: set[str] = field(default_factory=set)
    idle: int = 0
    nudged: bool = False
    force: bool = False  # prossimo passo con i soli strumenti di modifica
    refusals: int = 0  # letture chieste al passo di chiusura
    check_failures: dict[str, int] = field(default_factory=dict)
    progressed: bool = False
    stuck: bool = False
    nudge: str | None = None
    repeat_retried: bool = False  # il richiamo dopo «token repeat limit» è uno per gradino
    length_retried: bool = False  # anche quello dopo il tetto per risposta
    errors_retried: bool = False  # e quello dopo gli errori, sull'ultimo gradino
    quiet: bool = False  # il tetto è finito nel ragionamento: il prossimo passo senza
    no_think: bool = False  # di nuovo, o tempo quasi finito: senza fino alla fine

    def retry_length(
        self, reason: str, messages: list[ChatMessage], thought: bool, last_rung: bool = False
    ) -> bool:
        """True la prima volta che una risposta supera il tetto: richiamo e stesso modello. Se si è
        perso nel ragionamento, il passo dopo è senza; poi torna (misurato: spento fino alla fine,
        il resto del lavoro andava male). Se ci ricade e non c'è un modello migliore, si spegne."""
        if not LENGTH_LIMIT.search(reason):
            return False
        if self.length_retried:
            if not (last_rung and thought) or self.no_think:
                return False
            self.no_think = True
        self.length_retried, self.quiet = True, thought
        messages.append(ChatMessage(role="user", content=LENGTH_NUDGE))
        return True

    def retry_repeat(self, reason: str, messages: list[ChatMessage]) -> bool:
        """True la prima volta che Ollama ferma il modello perché ripete: si aggiunge un
        richiamo alla conversazione e si riprova con lo stesso modello prima di salire."""
        if self.repeat_retried or not REPEAT_LIMIT.search(reason):
            return False
        self.repeat_retried = True
        messages.append(ChatMessage(role="user", content=REPEAT_NUDGE))
        return True

    def retry_errors(
        self, reason: str, messages: list[ChatMessage], monitor: EscalationMonitor
    ) -> bool:
        """True la prima volta che gli strumenti falliscono troppo sull'ultimo gradino."""
        if self.errors_retried or not TOOL_ERRORS.search(reason):
            return False
        self.errors_retried = True
        monitor.reset()
        messages.append(ChatMessage(role="user", content=TOOL_ERRORS_NUDGE))
        return True

    def retry(
        self,
        reason: str,
        messages: list[ChatMessage],
        thought: bool,
        last_rung: EscalationMonitor | None = None,
    ) -> bool:
        """Lo stesso modello merita un altro tentativo, con un richiamo? `last_rung`: il controllo
        dei loop, se non c'è un modello più capace a cui passare."""
        return (
            self.retry_repeat(reason, messages)
            or self.retry_length(reason, messages, thought, last_rung is not None)
            or (last_rung is not None and self.retry_errors(reason, messages, last_rung))
        )

    def think(self, rung: Rung) -> bool | None:
        return False if rung.think and (self.quiet or self.no_think) else rung.think

    def settle(self, reason: str | None) -> str | None:
        """Bloccato (ripete, cerca a vuoto): prima si chiude con quello che ha; si sale solo se
        nemmeno la risposta regge."""
        if reason is not None and is_stuck(reason) and not self.nudged:
            self.stuck = True
            return None
        return reason

    def start_step(self) -> None:
        self.progressed, self.stuck, self.nudge = False, False, None
        self.quiet = False

    def on_result(self, call: ToolCall, result: ToolResult) -> None:
        key = progress_key(call, result)
        if key is not None and key not in self.seen:
            self.seen.add(key)
            self.progressed = True
        # Lo stesso controllo che fallisce ancora: le modifiche fatte in mezzo non hanno
        # risolto niente (visto dal vivo: 4 proposte sullo stesso file e «php -l» sempre in
        # errore, senza che il richiamo scattasse).
        if failing_check(call, result):
            command = str(call.arguments.get("command") or "").strip()
            self.check_failures[command] = self.check_failures.get(command, 0) + 1
            if self.check_failures[command] >= CHECK_FAILURES:
                self.progressed, self.stuck = False, True
                self.nudge = CHECK_NUDGE.format(command=command)

    def end_step(self, last_steps: bool) -> str | None:
        """Fine di un passo con strumenti: il richiamo da aggiungere (una volta), se serve."""
        self.idle = 0 if self.progressed else self.idle + 1
        if not (self.stuck or self.idle >= IDLE_NUDGE or last_steps):
            return None
        if self.stuck or self.idle >= IDLE_FORCE or last_steps:
            self.force = True
        if self.nudged:
            return None
        self.nudged = True
        if self.idling:
            return self.nudge or CLOSE_NUDGE
        return BUDGET_NUDGE

    @property
    def idling(self) -> bool:
        """Gira a vuoto (e non: ha solo finito i passi)."""
        return self.stuck or self.idle >= IDLE_NUDGE


def failing_check(call: ToolCall, result: ToolResult) -> bool:
    """Un comando di verifica eseguito che esce con errore (non uno rifiutato o scaduto)."""
    if call.name != "run_command":
        return False
    code = result.display.get("exit_code")
    return isinstance(code, int) and code != 0


def is_stuck(reason: str) -> bool:
    """Il controllo dei loop vede un modello che gira a vuoto (non un errore degli strumenti)."""
    return any(word in reason for word in STUCK_REASONS)


def progress_key(call: ToolCall, result: ToolResult) -> str | None:
    """Cosa porta di nuovo un risultato: file e righe lette, ricerca con il suo esito, modifica
    riuscita. None se non porta niente (errore, lettura ripetuta)."""
    if result.is_error or result.display.get("repeated"):
        return None
    if call.name in EDITING_TOOLS:
        return f"edit:{call.id}"  # ogni modifica riuscita è un passo avanti
    if call.name == "read_file":
        d = result.display
        return f"read:{d.get('path')}:{d.get('start')}-{d.get('end')}"
    text = result.for_model()
    return (
        f"{call.name}:{json.dumps(call.arguments, sort_keys=True, default=str)}:{hash(text[:2000])}"
    )


class ExecutionTimeout(Exception):
    """Il tempo dell'esecuzione è finito mentre il modello scriveva."""


# --- streaming -----------------------------------------------------------------------------


def _grown_context(rung: Rung, estimate: int, context: int, gpu_limit: int | None) -> int:
    """Accorciare non è bastato (chat fatta di risposte, non di letture): meglio un contesto più
    grande, in parte sulla CPU, di una risposta troncata. Visto dal vivo: prompt di 8113 token su
    8192, risposta interrotta dopo 79."""
    if context != gpu_limit or needed_context(estimate) <= context:
        return context
    return max(context, num_ctx_for(rung, estimate, 0))


async def _close(
    final: FinalCheck, goal: GoalCheck, provider: ModelProvider, rung: Rung, content: str,
    context: int | None, deadline: float | None, auto_applied: dict[str, list[str]],
) -> AsyncIterator[ServerSentEvent]:  # fmt: skip
    """Prima i test; se passano (o non ce ne sono) il giudice sull'obiettivo; se nessuno dei due
    rimanda indietro il lavoro si consegna."""
    goal.fix, goal.spent = [], []
    async for event in final.close(rung.model, content):
        yield event
    if not final.fix and not final.problem:
        async for event in goal.review(final.changed(), provider, rung, content, context, deadline):
            yield event
    if not final.fix and not goal.fix:
        async for event in deliver(
            final.sessionmaker, final.prepared, final, goal.verdict, auto_applied
        ):
            yield event


def _deadline(started: float, max_minutes: int) -> float | None:
    return started + max_minutes * 60 * GOAL_TIME if max_minutes else None


def _no_answer(steps: int, max_steps: int) -> str:
    if steps >= max_steps:
        return f"raggiunto il limite di {max_steps} passi senza una risposta finale"
    return "richiamato a chiudere, ha continuato a chiamare strumenti"


def _plus(total: float | None, cost: float | None) -> float | None:
    return total if cost is None else (total or 0) + cost


def _answer_meta(
    prepared: PreparedChat, rung: Rung, filled: dict[str, int] | None
) -> dict[str, Any]:
    """Dettagli salvati con la risposta finale."""
    meta: dict[str, Any] = {}
    if prepared.auto and prepared.auto_start:
        meta["auto"] = {"start": prepared.auto_start, "end": rung_key(rung)}
    if prepared.context:
        meta["context"] = prepared.context  # fonti, per rivederle dopo
    if filled:
        meta["window"] = filled  # quanto è pieno il contesto
    return meta


async def _remember(prepared: PreparedChat, message_id: uuid.UUID | None) -> None:
    # Memoria delle conversazioni: la risposta diventa cercabile.
    if message_id is not None and (indexer := get_indexer()):
        if indexer.inline_turns:
            await indexer.remember_turn(message_id)
        else:
            indexer.schedule_turn(message_id)
    # Memoria a lungo termine: i ricordi si estraggono a conversazione ferma (ogni turno sposta
    # l'attesa).
    if memory := get_memory():
        memory.schedule_extraction(prepared.conversation_id)


async def stream_reply(
    provider: ModelProvider,
    sessionmaker: async_sessionmaker[AsyncSession],
    prepared: PreparedChat,
    *,
    num_ctx: int | None = None,
    max_steps: int = 12,
    max_tokens: int = 0,
    max_minutes: int = 0,
    read_tokens: int = 0,
) -> AsyncIterator[ServerSentEvent]:
    """Eventi SSE: meta → per ogni passo (step? thinking|token|tool_call|tool_result|proposal)*
    → done | error. In Auto anche: escalate (cambio di modello locale) ed escalation_request
    (serve la conferma per un modello remoto: lo stream si chiude)."""
    rung_index = 0
    rung = prepared.ladder[0]
    yield ServerSentEvent(
        event="meta",
        data={
            "conversation_id": str(prepared.conversation_id),
            "model": rung.model,
            "think": rung.think,
            "auto": prepared.auto,
            "created": prepared.created,
            "workspace_id": str(prepared.workspace_id) if prepared.workspace_id else None,
            "tools": bool(prepared.tools),
            "request_id": prepared.request_id,
            "specialist": prepared.specialist,
            "specialist_reason": prepared.specialist_reason,
            "specialist_candidates": prepared.specialist_candidates,
            "skills": prepared.skills,
        },
    )
    if prepared.context:
        yield ServerSentEvent(event="context", data=prepared.context)
    if prepared.image is not None:
        async for event in _generate_images(provider, sessionmaker, prepared, rung):
            yield event
        return
    if prepared.auto and rung.remote and not prepared.remote_ok:
        # Nessun modello locale adatto: anche il primo passo verso il cloud va confermato.
        yield ServerSentEvent(
            event="escalation_request",
            data={
                "from": "Auto",
                "to": rung.model,
                "to_label": rung.label,
                "reason": "nessun modello locale adatto a questa richiesta",
            },
        )
        return
    messages = list(prepared.history)
    prepared.seen_reads.clear()  # un altro tentativo non vede le letture del precedente
    prepared.commands_run.clear()
    turn_start = len(messages)
    warned_context = False
    warned_gpu = False
    token_ratio = 1.0  # token veri / stimati, dall'ultimo passo

    # Totali della richiesta (tutti i passi): token in ingresso/uscita e tempi.
    totals: dict[str, int] = dict.fromkeys(STAT_KEYS, 0)
    # Passi in cui Ollama ha dovuto ricaricare il modello (contesto cambiato, o un'altra app che
    # usa lo stesso Ollama): perde la cache del prompt e costa secondi a ogni passo.
    reloads = 0
    # Token che costano (modelli remoti): il budget in token dell'esecuzione conta questi. Un
    # modello locale rimanda tutta la conversazione a ogni passo (visto dal vivo: 180.000 token
    # in 12 passi, gratis) e resta limitato da tempo e passi.
    paid_tokens = 0
    cost_total: float | None = None  # dollari, solo se il modello ha un prezzo
    hardware: dict[str, Any] | None = None
    monitor = EscalationMonitor()
    mine = _RungProposals(prepared)
    final = FinalCheck(sessionmaker, prepared)
    goal = GoalCheck(prepared)
    parts: list[str] = []
    usage: Usage | None = None
    step_saved = True
    written = thought_chars = 0  # caratteri dell'ultimo passo: testo e ragionamento
    step = 0  # passi totali, per la UI
    # Velocità dell'ultimo passo (modello, token/s): mentre il modello scrive una chiamata a uno
    # strumento Ollama non manda niente, e la UI stima l'avanzamento da qui.
    speed: dict[str, object] | None = None
    steps_on_rung = 0
    # Progresso (vedi progress_key): chi non trova niente di nuovo viene richiamato a chiudere e
    # poi chiamato senza strumenti, invece di consumare tutti i passi e passare a un altro
    # modello che ricomincia (visto dal vivo: bonsai-2:27b, 12 passi a rileggere).
    progress = Progress()
    started = time.monotonic()
    context: int | None = None  # del modello locale, deciso a ogni passo
    deadline = _deadline(started, max_minutes)

    auto_applied: dict[str, list[str]] = {}

    def done(message_id: uuid.UUID | None, filled: dict[str, int] | None) -> ServerSentEvent:
        return ServerSentEvent(event="done", data={
            "message_id": str(message_id),
            "request_id": prepared.request_id,
            "steps": step,
            "model": rung.model,
            "think": rung.think,
            "remote": rung.remote,
            **totals,
            "reloads": reloads,
            "window": filled,
            "cost_usd": round(cost_total, 6) if cost_total is not None else None,
            **(hardware or {}),
            **auto_applied,
        })  # fmt: skip

    async def stop_here(reason: str) -> AsyncIterator[ServerSentEvent]:
        """Non si va avanti: tempo finito, o nessun modello ce la fa. In chat, se ci sono modifiche
        proposte, si consegnano dicendo a che punto sono; altrimenti (e al tavolo, che ha i suoi
        tentativi) è un errore."""
        pending = final.pending() if prepared.actor == "chat" else []
        if not pending:
            yield ServerSentEvent(event="error", data={"message": reason})
            return
        async for event in final.verdict(rung.model):
            yield event
        text = STOPPED.format(
            reason=reason.rstrip("."), files=", ".join(f"`{p}`" for p in pending),
            tests=" I test del progetto passano." if final.passed else "",
        ) + final.warning()  # fmt: skip
        yield ServerSentEvent(event="token", data={"text": text})
        message_id = await _save_message(
            sessionmaker,
            _assistant_row(prepared, rung.model, text, [], None, hardware,
                           _answer_meta(prepared, rung, None) or None, None),
        )  # fmt: skip
        yield done(message_id, None)
        await _remember(prepared, message_id)

    try:
        while True:
            # Budget dell'esecuzione (Q3): token e tempo di tutto il giro, prima di ogni passo.
            # I passi restano per gradino (poi si sale nella scala Auto).
            exceeded = check_execution(
                steps=0, max_steps=0, tokens=paid_tokens,
                max_tokens=max_tokens, minutes=(time.monotonic() - started) / 60,
                max_minutes=max_minutes,
            )  # fmt: skip
            if exceeded is not None:
                yield ServerSentEvent(event="budget", data=exceeded.as_dict())
                async for event in stop_here(exceeded.reason):
                    yield event
                return
            reason: str | None = None
            skip = skipped_rung(prepared, rung, rung_index, steps_on_rung)
            if steps_on_rung >= max_steps:
                reason = f"raggiunto il limite di {max_steps} passi senza una risposta finale"
            elif skip is not None:
                reason = f"saltato, in errore poco fa: {skip.reason}"
            else:
                if step:
                    yield ServerSentEvent(event="step", data={
                        "index": step, **({"speed": speed} if speed else {}),
                    })  # fmt: skip
                elif rung_index and prepared.auto_start:
                    # Conta come partenza il primo modello chiamato: ogni salto altrimenti
                    # peserebbe come un altro insuccesso nelle statistiche dei 30 giorni.
                    prepared = replace(prepared, auto_start=rung_key(rung))
                step += 1
                steps_on_rung += 1
                parts, calls, usage, step_saved = [], [], None, False
                tools: list[dict[str, object]] | None = None
                final_step = False
                gpu_limit: int | None = None
                try:
                    # Un agente CLI usa i propri strumenti (sola lettura) nella cartella del
                    # workspace; un modello riceve i nostri strumenti.
                    is_agent = "agent" in rung.capabilities
                    system = prepared.agent_system if is_agent else prepared.system
                    if is_agent and system and prepared.overlay:
                        system += _overlay_note(prepared)
                    with_system = (
                        [ChatMessage(role="system", content=system), *messages]
                        if system
                        else messages
                    )
                    tools = None if is_agent else (prepared.tools or None)
                    if tools and prepared.tools_optional and "tools" not in rung.capabilities:
                        tools = None
                    # Ultimo passo del gradino, o modello richiamato a chiudere: senza
                    # strumenti deve rispondere con quello che ha.
                    final_step = bool(tools) and (progress.force or steps_on_rung >= max_steps)
                    if final_step:
                        # Restano solo gli strumenti di modifica: chi deve proporre modifiche
                        # può farlo (visto dal vivo: richiamato a proporle, poi chiamato senza
                        # strumenti); leggere e cercare no.
                        tools = [t for t in tools or [] if _tool_name(t) in EDITING_TOOLS] or None
                    # Contesto calcolato sulla conversazione: senza, Ollama userebbe il suo
                    # valore predefinito e taglierebbe in silenzio le chat lunghe.
                    raw_estimate = estimate_tokens(with_system, None, tools)
                    # Stima corretta con i token veri del passo prima (Ollama li conta): sotto
                    # stima il contesto chiesto è troppo piccolo e la richiesta viene tagliata.
                    estimate = int(raw_estimate * token_ratio)
                    if not warned_context and not fits(rung, estimate):
                        warned_context = True
                        yield ServerSentEvent(event="notice", data={
                            "text": f"La conversazione (~{estimate} token) supera il contesto di "
                                    f"{rung.label} ({rung.context}): le parti più vecchie "
                                    "verranno ignorate dal modello.",
                        })  # fmt: skip
                    # Un agente tiene lo stesso contesto per tutto il lavoro, anche al passo di
                    # chiusura senza strumenti: cambiarlo fa ricaricare il modello e rileggere
                    # il prompt (visto dal vivo: 17-27 s a ogni salita di gradino).
                    context = num_ctx_for(
                        rung, estimate, (num_ctx or 0) if (tools or prepared.tools) else 0
                    )
                    # Un modello locale non va oltre il contesto che sta nella sua GPU: oltre,
                    # Ollama lo sposterebbe in parte sulla CPU (lentissimo). Si accorcia invece.
                    gpu_limit = None if is_agent else await summary.gpu_limit(provider, rung)
                    if gpu_limit and context > gpu_limit:
                        context = gpu_limit
                    # Non sta più: la parte vecchia diventa appunti scritti dal modello, pezzo per
                    # pezzo, e si riparte da richiesta + appunti + ultimi passi (il modello non
                    # perde quello che ha letto, come succede accorciando).
                    if (
                        not is_agent
                        and needed_context(estimate) > context * CONTEXT_MARGIN
                        and (split := checkpoint.split(messages, turn_start)) is not None
                    ):
                        cp_head, cp_old, cp_recent = split
                        yield ServerSentEvent(event="notice", data={
                            "text": "Conversazione lunga: scrivo gli appunti del lavoro fatto "
                                    "per ripartire da lì…",
                        })  # fmt: skip
                        try:
                            notes, notes_parts = await checkpoint.write_notes(
                                provider, rung.model, rung.think, checkpoint.request_of(cp_head),
                                cp_old, context,
                            )  # fmt: skip
                        except ProviderError as exc:
                            log.warning("Appunti non scritti (%s): si accorcia", exc)
                            notes, notes_parts = "", 0
                        if notes:
                            messages = checkpoint.rebuild(cp_head, notes, cp_recent)
                            with_system = (
                                [ChatMessage(role="system", content=system), *messages]
                                if system
                                else messages
                            )
                            raw_estimate = estimate_tokens(with_system, None, tools)
                            estimate = int(raw_estimate * token_ratio)
                            yield ServerSentEvent(event="notice", data={
                                "text": f"Appunti scritti ({len(cp_old)} messaggi in {notes_parts} "
                                        "parti): si riparte da richiesta, appunti e ultimi passi.",
                                "detail": notes,
                            })  # fmt: skip
                    # Oltre il contesto Ollama taglierebbe i messaggi più vecchi, richiesta
                    # compresa: si accorciano prima i risultati vecchi degli strumenti (con un
                    # margine: la stima in caratteri sbaglia di qualche punto percentuale).
                    if not is_agent and needed_context(estimate) > context * CONTEXT_MARGIN:
                        with_system, omitted = compact_for_context(
                            with_system, int(context * CONTEXT_MARGIN), None, tools
                        )
                        if omitted:
                            yield ServerSentEvent(event="notice", data={
                                "text": f"Conversazione lunga: {omitted} risultati vecchi degli "
                                        "strumenti accorciati per stare nel contesto di "
                                        f"{rung.label} ({context} token).",
                            })  # fmt: skip
                            raw_estimate = estimate_tokens(with_system, None, tools)
                            estimate = int(raw_estimate * token_ratio)
                    grown = _grown_context(rung, estimate, context, gpu_limit)
                    if grown > context and not warned_gpu:
                        warned_gpu = True
                        yield ServerSentEvent(event="notice", data={
                            "text": f"La chat non sta più nei {context} token adatti alla GPU: "
                                    f"{rung.label} passa a {grown} e può rallentare. "
                                    "Riassumi la chat per tornare veloce.",
                        })  # fmt: skip
                    context = grown
                    written, checked_at = 0, 0
                    # Anche il ragionamento può girare a vuoto (visto: qwen3:8b+think, 12.288
                    # token di ragionamento ripetuto in 200 s): stesso controllo.
                    thought: list[str] = []
                    thought_chars, thought_checked = 0, 0
                    async for event in provider.chat_stream(
                        rung.model,
                        with_system,
                        think=progress.think(rung),
                        tools=tools,
                        num_ctx=context,
                        workdir=prepared.workspace_root if is_agent else None,
                    ):
                        match event:
                            case TextDelta(text=text):
                                parts.append(text)
                                written += len(text)
                                yield ServerSentEvent(event="token", data={"text": text})
                                # Mentre scrive: un ciclo o il tempo dell'esecuzione finito
                                # fermano la risposta (prima solo il tetto di token, a fine).
                                if written - checked_at >= CHECK_EVERY_CHARS:
                                    checked_at = written
                                    if loop := repeating("".join(parts)):
                                        raise RunawayAnswer(f"il modello {loop}")
                                    if (
                                        max_minutes
                                        and (time.monotonic() - started) / 60 >= max_minutes
                                    ):
                                        raise ExecutionTimeout()
                            case ThinkingDelta(text=text):
                                yield ServerSentEvent(event="thinking", data={"text": text})
                                thought.append(text)
                                thought_chars += len(text)
                                if thought_chars - thought_checked >= CHECK_EVERY_CHARS:
                                    thought_checked = thought_chars
                                    if loop := repeating("".join(thought)):
                                        raise RunawayAnswer(f"il ragionamento {loop}")
                                    if (
                                        max_minutes
                                        and (time.monotonic() - started) / 60 >= max_minutes
                                    ):
                                        raise ExecutionTimeout()
                            case ToolCallDelta(call=call):
                                calls.append(call)
                            case Usage():
                                usage = event
                                if event.tokens_in and raw_estimate and not is_agent:
                                    token_ratio = min(2.0, max(1.0, event.tokens_in / raw_estimate))
                                if event.gen_ms and event.tokens_out:
                                    speed = {"model": rung.model, "tokens_per_s": round(
                                        event.tokens_out * 1000 / event.gen_ms, 1
                                    )}  # fmt: skip
                except ExecutionTimeout:
                    yield ServerSentEvent(event="retract", data={})
                    step_saved, parts = True, []  # la frase a metà non resta nella chat
                    exceeded = Exceeded(
                        "Execution", "tempo", (time.monotonic() - started) / 60, max_minutes
                    )
                    yield ServerSentEvent(event="budget", data=exceeded.as_dict())
                    async for event in stop_here(exceeded.reason):
                        yield event
                    return
                except RunawayAnswer as exc:
                    yield ServerSentEvent(event="retract", data={})  # il testo ripetuto sparisce
                    parts = []
                    if not prepared.auto:
                        yield ServerSentEvent(event="error", data={
                            "message": f"Risposta fermata: {exc}. Riprova o scegli un altro "
                            "modello."
                        })  # fmt: skip
                        return
                    reason = str(exc)
                except ProviderError as exc:
                    if rung.remote:
                        model_health.record(rung.model, str(exc))
                    elif prepared.auto:
                        model_health.record_local_load(rung.model, str(exc))
                    if not prepared.auto:
                        raise
                    reason = f"errore del modello: {exc}"

                if reason is None:
                    for key in totals:
                        totals[key] += getattr(usage, key, None) or 0
                    if usage is not None and (usage.load_ms or 0) >= RELOAD_MS:
                        reloads += 1
                    if rung.remote and usage is not None:
                        paid_tokens += (usage.tokens_in or 0) + (usage.tokens_out or 0)
                    step_cost = step_price(rung, usage)
                    cost_total = _plus(cost_total, step_cost)
                    hardware = await _hardware(provider, rung) or hardware
                    yield ServerSentEvent(event="step_usage", data={
                        "index": step, "model": rung.model, "think": rung.think,
                        "tokens_in": usage.tokens_in if usage else None,
                        "tokens_out": usage.tokens_out if usage else None,
                        "duration_ms": usage.duration_ms if usage else None,
                        "cost_usd": step_cost, "tools": [c.name for c in calls],
                    })  # fmt: skip
                    billed = usage
                    content = "".join(parts)
                    if (
                        final_step
                        and calls
                        and len(content.strip()) < ANNOUNCEMENT_CHARS
                        and not any(c.name in EDITING_TOOLS for c in calls)
                    ):
                        # Chiede ancora di leggere o cercare: la prima volta gli si risponde che
                        # ora non si può (visto dal vivo: bonsai-2:27b scavalcato subito, senza
                        # saperlo); la seconda si sale.
                        progress.refusals += 1
                        if progress.refusals > 1:
                            calls = []
                    elif final_step and calls:
                        calls = [c for c in calls if c.name in EDITING_TOOLS]
                    if final_step and not calls and not content.strip():
                        reason = _no_answer(steps_on_rung, max_steps)
                    if not calls and tools:
                        recovered = extract_text_tool_calls(content, TOOL_NAMES)
                        if recovered:
                            # Il testo era una chiamata: la UI lo toglie e mostra la chiamata.
                            calls, content = recovered, ""
                            yield ServerSentEvent(event="retract", data={})
                    if not calls and content.strip() and prepared.auto:
                        problem = await _answer_check(
                            provider, prepared, rung_index, content, turn_start, messages
                        )
                        if problem:
                            # La risposta non va: la UI la toglie e si sale di gradino.
                            yield ServerSentEvent(event="retract", data={})
                            reason = problem
                    if reason is None and not calls and content.strip():
                        # Ha modificato del codice: si prova prima di consegnarlo.
                        async for event in _close(final, goal, provider, rung, content, context,
                                                  deadline, auto_applied):  # fmt: skip
                            yield event
                        billed, check_tokens, check_cost = goal.bill(usage, totals)
                        paid_tokens += check_tokens
                        step_cost = _plus(step_cost, check_cost)
                        cost_total = _plus(cost_total, check_cost)
                        if fix := final.fix or goal.fix:
                            messages.extend(fix)
                            step_saved, steps_on_rung, progress = True, 0, Progress()
                            monitor.reset()
                            continue
                        content = final.content + goal.warning()
                    if reason is not None:
                        step_saved = True  # risposta scartata: non entra nella storia
                        content = ""
                    filled = summary.window(rung, gpu_limit, usage)
                    meta = {} if calls else _answer_meta(prepared, rung, filled) | auto_applied
                    message_id = None
                    if reason is None:
                        message_id = await _save_message(
                            sessionmaker,
                            _assistant_row(
                                prepared,
                                rung.model,
                                content,
                                calls,
                                billed,
                                hardware,
                                meta or None,
                                step_cost,
                            ),
                        )
                    step_saved = True
                    if reason is None:
                        messages.append(
                            ChatMessage(role="assistant", content=content, tool_calls=tuple(calls))
                        )

                    if reason is not None:
                        pass
                    elif not calls:
                        if content.strip() or not prepared.auto:
                            if "agent" in rung.capabilities:
                                async for patch_event in _cli_patches(
                                    sessionmaker, prepared, rung.model, content
                                ):
                                    yield patch_event
                            yield done(message_id, filled)
                            await _remember(prepared, message_id)
                            return
                        reason = "risposta vuota"
                    else:
                        progress.start_step()
                        for call in calls:
                            yield ServerSentEvent(
                                event="tool_call",
                                data={
                                    "id": call.id,
                                    "name": call.name,
                                    "arguments": call.arguments,
                                },
                            )
                            side: asyncio.Queue[tuple[str, dict[str, Any]]] = asyncio.Queue()

                            async def emit(name: str, data: dict[str, Any], q=side) -> None:  # noqa: ANN001
                                await q.put((name, data))

                            repeated = (
                                CLOSE_ONLY
                                if final_step and call.name not in EDITING_TOOLS
                                else duplicate_read(messages, call)
                            )
                            failed_before = None if repeated else repeated_failure(messages, call)
                            running = asyncio.create_task(
                                _already_read(repeated)
                                if repeated is not None
                                else _already_failed(failed_before)
                                if failed_before is not None
                                else _execute_tool(sessionmaker, prepared, call, emit)
                            )
                            try:
                                while not running.done() or not side.empty():
                                    getter = asyncio.create_task(side.get())
                                    finished, _ = await asyncio.wait(
                                        {running, getter}, return_when=asyncio.FIRST_COMPLETED
                                    )
                                    if getter in finished:
                                        name, data = getter.result()
                                        yield ServerSentEvent(
                                            event=name, data={**data, "call_id": call.id}
                                        )
                                    else:
                                        getter.cancel()
                            finally:
                                if not running.done():
                                    running.cancel()  # Stop: il comando non resta in attesa
                            result, proposal = running.result()
                            yield ServerSentEvent(
                                event="tool_result",
                                data={
                                    "id": call.id,
                                    "name": call.name,
                                    "ok": not result.is_error,
                                    "display": result.display,
                                    "preview": result.for_model()[:TOOL_PREVIEW_CHARS],
                                },
                            )
                            if proposal is not None:
                                mine.calls.append((call.id, proposal))
                                yield ServerSentEvent(
                                    event="proposal", data=proposal.model_dump(mode="json")
                                )
                            messages.append(
                                ChatMessage(
                                    role="tool",
                                    content=result.for_model(),
                                    tool_name=call.name,
                                    tool_call_id=call.id,
                                )
                            )
                            progress.on_result(call, result)
                            final.on_result(call, result)
                            if prepared.auto and reason is None:
                                reason = progress.settle(
                                    monitor.on_tool_result(
                                        call.name, call.arguments, not result.is_error
                                    )
                                )

                        # Ha già letto molto (read_tokens): chiude con quello che ha, come
                        # all'ultimo passo.
                        read_enough = 0 < read_tokens <= totals["tokens_in"]
                        late = 0 < max_minutes * CLOSING_TIME * 60 <= time.monotonic() - started
                        if late:
                            progress.no_think = True  # il ragionamento può durare minuti
                        if reason is None and (nudge := progress.end_step(
                            steps_on_rung >= max_steps - 1 or read_enough or late
                        )):  # fmt: skip
                            messages.append(ChatMessage(role="user", content=nudge))
                            yield ServerSentEvent(event="notice", data={
                                "text": f"Letti già {totals['tokens_in']:,} token: chiedo di "
                                        "chiudere con quello che ha.".replace(",", ".")
                                if read_enough else "Nessun progresso da qualche passo: chiedo "
                                "di chiudere con quello che ha."
                                if progress.idling else "Tempo quasi finito: chiedo di chiudere "
                                "con quello che ha."
                                if late else "Passi quasi finiti: chiedo di chiudere "
                                "con quello che ha.",
                            })  # fmt: skip

            if reason is None or (
                prepared.auto
                and progress.retry(
                    reason,
                    messages,
                    thought_chars > written,
                    monitor if rung_index + 1 >= len(prepared.ladder) else None,
                )
            ):
                continue

            # --- il modello corrente non ce la fa ---------------------------------------
            next_index = rung_index + 1
            if not prepared.auto or next_index >= len(prepared.ladder):
                suffix = (
                    ""
                    if not prepared.auto
                    else " e non ci sono modelli più capaci nella scala Auto"
                )
                async for event in stop_here(f"{reason[:1].upper()}{reason[1:]}{suffix}."):
                    yield event
                return
            target = prepared.ladder[next_index]
            if target.remote and not prepared.remote_ok:
                yield ServerSentEvent(
                    event="escalation_request",
                    data={
                        "from": rung.label,
                        "to": target.model,
                        "to_label": target.label,
                        "reason": reason,
                    },
                )
                return
            yield ServerSentEvent(
                event="escalate",
                data={"from": rung.label, "to": target.model, "to_label": target.label,
                      "think": target.think, "reason": reason},
            )  # fmt: skip
            withdrawn, events = await mine.hand_over(
                sessionmaker, monitor.gave_up_editing, rung.label, target.label
            )
            for event in events:
                yield event
            # Il modello successivo riceve i fatti (strumenti) ma non i tentativi falliti.
            messages = clean_handoff(messages, turn_start, rung.label, reason, withdrawn)
            rung_index, rung = next_index, target
            steps_on_rung = 0
            progress = Progress()
            monitor.reset()
    except ProviderError as exc:
        yield ServerSentEvent(event="error", data={"message": str(exc)})
    finally:
        # Client disconnesso (es. pulsante Stop): conserva quanto generato nel passo in corso.
        if not step_saved and parts:
            await asyncio.shield(
                _save_message(
                    sessionmaker, _assistant_row(prepared, rung.model, "".join(parts), [], usage)
                )
            )


class _RungProposals:
    """Le proposte del gradino in corso e i file in sospeso com'erano quando è partito.

    Chi non riesce a modificare lascia proposte a metà o sbagliate, che il successivo non può
    togliere (visto dal vivo: la revisione bocciava due volte per un file lasciato da un modello
    sostituito). Al cambio di modello si ritirano: si riparte dai file di prima."""

    def __init__(self, prepared: PreparedChat) -> None:
        self.prepared = prepared
        self.calls: list[tuple[str, ProposalOut]] = []  # (id della chiamata, proposta)
        self.before = dict(prepared.overlay or {})

    async def hand_over(
        self,
        sessionmaker: async_sessionmaker[AsyncSession],
        gave_up: bool,
        failed: str,
        successor: str,
    ) -> tuple[dict[str, str], list[ServerSentEvent]]:
        """Restituisce le chiamate ritirate (id → file) e gli eventi per la UI."""
        withdrawn: dict[str, str] = {}
        events: list[ServerSentEvent] = []
        if gave_up and self.calls:
            removed = await self._reject(sessionmaker)
            withdrawn = {call_id: p.path for call_id, p in self.calls}
            events = [
                ServerSentEvent(event="proposal", data=p.model_dump(mode="json")) for p in removed
            ]
            if removed:
                files = ", ".join(sorted({p.path for p in removed}))
                events.append(ServerSentEvent(event="notice", data={
                    "text": f"Ritirate le modifiche proposte da {failed} ({files}): "
                            f"{successor} riparte dai file di prima.",
                }))  # fmt: skip
        self.calls, self.before = [], dict(self.prepared.overlay or {})
        return withdrawn, events

    async def _reject(self, sessionmaker: async_sessionmaker[AsyncSession]) -> list[ProposalOut]:
        """Rifiuta quelle ancora in sospeso. L'overlay si cambia sul posto: al tavolo di lavoro
        è condiviso con i compiti successivi."""
        removed: list[ProposalOut] = []
        async with sessionmaker() as session:
            for _, proposal in self.calls:
                row = await session.get(EditProposal, proposal.id)
                if row is not None and row.status == "pending":
                    reject_proposal(row)
                    removed.append(ProposalOut.model_validate(row))
            await session.commit()
        overlay = self.prepared.overlay
        if overlay is not None:
            for path in {p.path for p in removed}:
                if path in self.before:
                    overlay[path] = self.before[path]
                else:
                    overlay.pop(path, None)
        return removed


async def _cli_patches(
    sessionmaker: async_sessionmaker[AsyncSession],
    prepared: PreparedChat,
    model: str,
    content: str,
) -> AsyncIterator[ServerSentEvent]:
    """Un agente CLI lavora in sola lettura e scrive le modifiche come diff nella risposta: se chi
    risponde può proporre modifiche, ogni diff diventa una proposta, come se avesse chiamato lo
    strumento (stessa policy, registro e ricevute). Nulla cambia nei file senza l'utente."""
    from collections.abc import Iterator
    from dataclasses import replace
    from pathlib import Path
    from uuid import uuid4

    from app.runtime.capabilities import cli_patch_tool, cli_withdraw_tool
    from app.services.proposals import DEV_NULL, extract_diffs, extract_withdrawals

    if not prepared.workspace_id or "propose_edit" not in offered_tools(prepared):
        return
    patches = extract_diffs(content)
    withdrawals = extract_withdrawals(content)
    if not patches and not withdrawals:
        return
    allowed = replace(prepared, tools=[*prepared.tools, cli_patch_tool(), cli_withdraw_tool()])

    def call_of(name: str, **arguments: str) -> ToolCall:
        return ToolCall(id=f"diff-{uuid4().hex[:12]}", name=name, arguments=arguments)

    def planned() -> Iterator[ToolCall]:
        overlay, root = prepared.overlay or {}, Path(prepared.workspace_root or "")
        # Prima i ritiri: i diff della stessa risposta si appoggiano a ciò che resta.
        # «RITIRA» più lo stesso file da zero: si ritira tutto, non solo l'ultima modifica, o la
        # riscrittura viene rifiutata (visto dal vivo: test giusti scartati).
        rewritten = {path for path, diff in patches if diff.startswith(f"{DEV_NULL}\n")}
        for path, whole in withdrawals:
            if not whole and (path not in rewritten or (root / path).is_file()):
                yield call_of("withdraw_edit", path=path)
                continue
            # Solo un file che esiste unicamente tra le proposte: cancellarne uno vero non si fa.
            while path in overlay and not (root / path).is_file():
                before = overlay[path]
                yield call_of("withdraw_edit", path=path)
                if overlay.get(path) == before:
                    break  # ritiro non riuscito: non insistere
        for path, diff in patches:
            yield call_of("propose_patch", path=path, diff=diff)

    for call in planned():
        await _save_message(sessionmaker, _assistant_row(prepared, model, "", [call], None))
        yield ServerSentEvent(
            event="tool_call", data={"id": call.id, "name": call.name, "arguments": call.arguments}
        )
        result, proposal = await _execute_tool(sessionmaker, allowed, call)
        yield ServerSentEvent(event="tool_result", data={
            "id": call.id, "name": call.name, "ok": not result.is_error,
            "display": result.display, "preview": result.for_model()[:TOOL_PREVIEW_CHARS],
        })  # fmt: skip
        if proposal is not None:
            yield ServerSentEvent(event="proposal", data=proposal.model_dump(mode="json"))


OVERLAY_NOTE_CHARS = 8_000


def _overlay_note(prepared: PreparedChat) -> str:
    """Un agente CLI legge i file dal disco: le modifiche proposte dai colleghi in questo lavoro
    (non ancora approvate) non le vede. Gliele diamo come diff, perché scriva sopra a quelle."""
    from pathlib import Path

    from app.services.proposals import unified_diff

    if not prepared.workspace_root or not prepared.overlay:
        return ""
    diffs = []
    for path, content in prepared.overlay.items():
        target = Path(prepared.workspace_root) / path
        before = target.read_text(encoding="utf-8", errors="replace") if target.is_file() else ""
        diffs.append(unified_diff(path, before, content))
    text = "".join(diffs)
    if len(text) > OVERLAY_NOTE_CHARS:
        text = text[:OVERLAY_NOTE_CHARS] + "\n[… troncato]"
    return (
        "\n\nModifiche già proposte dai colleghi in questo lavoro, NON ancora nei file che leggi "
        "(l'utente le applica prima delle tue): scrivi i tuoi diff sul file come diventa con "
        "queste, non sul file originale. Per togliere una di queste modifiche non scrivere un diff "
        "che la annulla: scrivi una riga «RITIRA: percorso/del/file» (toglie l'ultima su quel "
        "file; ripetila per toglierne altre).\n```diff\n" + text + "\n```"
    )
