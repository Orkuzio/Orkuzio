"""Scelte della modalità Auto che non dipendono dal database: funzioni pure, testate a parte.

- da che gradino partire: difficoltà della richiesta, gradino che ha funzionato nella
  conversazione (con un ritorno graduale verso il basso), gradini che falliscono spesso;
- quanto contesto serve, e quali modelli non lo reggono;
- quando una risposta "finita" in realtà non va bene;
- cosa passare al modello successivo quando si sale.
"""

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace

from app.agents.auto import Rung
from app.llm.base import ChatMessage

# --- gradino di partenza -----------------------------------------------------------------

COMPLEX_WORDS = re.compile(
    r"\b(progett\w*|architettur\w*|analizz\w*|dimostr\w*|refactor\w*|debug\w*|ottimizz\w*|"
    r"confront\w*|valuta\w*|strategi\w*|algoritm\w*|perch[eé]|design|architecture|analy[sz]e|"
    r"prove|optimi[sz]e|compare|trade-?offs?|why)\b",
    re.I,
)
CODE_SIGNS = re.compile(r"```|Traceback|Exception|error:|\bat .+\(.+:\d+\)", re.I)
LONG_REQUEST_CHARS = 1_500


def route_score(text: str) -> int:
    """0 = richiesta semplice. Ogni segnale di difficoltà alza di un gradino la partenza."""
    score = 0
    if len(text) > LONG_REQUEST_CHARS:
        score += 1
    if len(COMPLEX_WORDS.findall(text)) >= 1:
        score += 1
    if CODE_SIGNS.search(text):
        score += 1
    return score


def rung_key(rung: Rung) -> str:
    """Come la voce della scala nelle impostazioni (es. `@ollama/qwen3:8b+think`)."""
    return f"{rung.model}+think" if rung.think else rung.model


@dataclass(frozen=True)
class AutoTurn:
    """Un turno Auto concluso: gradino di partenza e gradino che ha risposto."""

    start: str
    end: str


STICKY_DECAY_TURNS = 3


def sticky_index(turns: Sequence[AutoTurn], keys: Sequence[str]) -> int:
    """Gradino da cui ripartire in una conversazione (turni dal più recente).

    Si riparte da quello che ha risposto l'ultima volta; dopo STICKY_DECAY_TURNS turni di fila
    senza bisogno di salire si prova un gradino più leggero."""
    if not turns or turns[0].end not in keys:
        return 0
    index = keys.index(turns[0].end)
    calm = 0
    for turn in turns:
        if turn.start != turn.end or turn.end != turns[0].end:
            break
        calm += 1
    if calm >= STICKY_DECAY_TURNS:
        index -= 1
    return max(index, 0)


@dataclass(frozen=True)
class RungStats:
    starts: int = 0
    successes: int = 0

    @property
    def rate(self) -> float | None:
        return self.successes / self.starts if self.starts else None


def rung_stats(turns: Sequence[AutoTurn]) -> dict[str, RungStats]:
    """Quante volte un gradino è stato il punto di partenza e quante ha risposto da solo."""
    stats: dict[str, RungStats] = {}
    for turn in turns:
        old = stats.get(turn.start, RungStats())
        stats[turn.start] = RungStats(old.starts + 1, old.successes + (turn.start == turn.end))
    return stats


UNRELIABLE_MIN_STARTS = 5
UNRELIABLE_RATE = 0.3


def start_index(
    ladder: Sequence[Rung],
    *,
    score: int,
    sticky: int,
    stats: dict[str, RungStats],
) -> int:
    """Primo gradino da provare: il più alto tra difficoltà e memoria della conversazione, poi
    si saltano quelli che falliscono quasi sempre. Mai un remoto: il cloud resta una scalata."""
    local = [i for i, r in enumerate(ladder) if not r.remote]
    if not local:
        return 0
    last_local = local[-1]
    index = min(max(score, sticky), last_local)
    while index < last_local:
        s = stats.get(rung_key(ladder[index]))
        if s is None or s.starts < UNRELIABLE_MIN_STARTS or (s.rate or 0) >= UNRELIABLE_RATE:
            break
        index += 1
    return index


# --- contesto ------------------------------------------------------------------------------

CHARS_PER_TOKEN = 3.0  # prudente: italiano e codice stanno sotto i 4 caratteri per token
REPLY_RESERVE_TOKENS = 2_048
CTX_BUCKETS = (8_192, 16_384, 32_768, 65_536, 131_072)


def estimate_tokens(
    messages: Sequence[ChatMessage], system: str | None, tools: Sequence[object] | None
) -> int:
    chars = len(system or "") + sum(len(m.content) for m in messages)
    chars += sum(len(json.dumps(c.arguments, default=str)) for m in messages for c in m.tool_calls)
    if tools:
        chars += len(json.dumps(list(tools), default=str))
    images = sum(len(m.images) for m in messages)
    return int(chars / CHARS_PER_TOKEN) + images * 1_000


def needed_context(estimate: int) -> int:
    return estimate + REPLY_RESERVE_TOKENS


def fits(rung: Rung, estimate: int) -> bool:
    return rung.context is None or rung.context >= needed_context(estimate)


KEEP_RECENT = 8  # gli ultimi messaggi si accorciano per ultimi: sono il lavoro in corso
RECENT_HEAD_CHARS = 2_000
LAST_HEAD_CHARS = 6_000
TRIMMED = "\n[… resto omesso per stare nel contesto: rileggi le righe che ti servono]"
OMITTED = "[risultato di {name} omesso per stare nel contesto: rileggilo se ti serve]"


def compact_for_context(
    messages: Sequence[ChatMessage], budget: int, system: str | None, tools: Sequence[object] | None
) -> tuple[list[ChatMessage], int]:
    """Accorcia i risultati degli strumenti più vecchi finché la conversazione sta in `budget`
    token (risposta compresa). La richiesta dell'utente e gli ultimi passi restano interi.
    Visto dal vivo: oltre il contesto Ollama taglia i messaggi più vecchi, la richiesta sparisce
    e il modello risponde «no user query found in messages». Ritorna (messaggi, accorciati)."""
    out = list(messages)
    omitted = 0
    if needed_context(estimate_tokens(out, system, tools)) <= budget:
        return out, 0
    names = {c.id: c.name for m in out for c in m.tool_calls}
    for i, message in enumerate(out[: max(0, len(out) - KEEP_RECENT)]):
        if message.role != "tool" or message.content.startswith("[risultato di"):
            continue
        name = message.tool_name or names.get(message.tool_call_id or "", "uno strumento")
        out[i] = replace(message, content=OMITTED.format(name=name))
        omitted += 1
        if needed_context(estimate_tokens(out, system, tools)) <= budget:
            return out, omitted
    # Non basta (contesti piccoli, letture grandi): anche i risultati recenti si accorciano,
    # tenendone l'inizio; l'ultimo per ultimo e solo quanto serve.
    tools_at = [i for i, m in enumerate(out) if m.role == "tool"]
    for keep in (RECENT_HEAD_CHARS, LAST_HEAD_CHARS):
        for i in tools_at if keep == LAST_HEAD_CHARS else tools_at[:-1]:
            text = out[i].content
            if len(text) > keep and not text.startswith("[risultato di"):
                out[i] = replace(out[i], content=text[:keep] + TRIMMED)
                omitted += 1
                if needed_context(estimate_tokens(out, system, tools)) <= budget:
                    return out, omitted
    return out, omitted


def num_ctx_for(rung: Rung, estimate: int, minimum: int) -> int:
    """Contesto da chiedere a Ollama. A scaglioni: cambiarlo fa ricaricare il modello, quindi
    si resta sullo stesso valore finché la conversazione non cresce di uno scaglione."""
    need = max(needed_context(estimate), minimum)
    value = next((b for b in CTX_BUCKETS if b >= need), CTX_BUCKETS[-1])
    return min(value, rung.context) if rung.context else value


# --- controllo della risposta ------------------------------------------------------------

REFUSAL = re.compile(
    r"^\W*(mi dispiace|non (posso|sono in grado|riesco|ho accesso)|non so\b|purtroppo non|"
    r"i('m| am) (sorry|not able|unable)|i can(no|')t|as an ai|i don'?t know)",
    re.I,
)
# Segnali di una risposta rotta (la lunghezza da sola non lo è: una risposta breve può essere
# giusta). Le soglie vere vengono dal benchmark della scala, per tipo di richiesta.
TOOL_CALL_LEAK = re.compile(
    r'^\s*(<tool_call>|\{\s*"(name|function|tool)"\s*:|```json\s*\{\s*"(name|function)")', re.I
)
PLACEHOLDER = re.compile(
    r"\[(inserire|inserisci|todo|placeholder|your [a-z ]+ here)[^\]]*\]|<\.\.\.>", re.I
)
CODE_REQUEST = re.compile(
    r"\b(scrivi|genera|crea|implementa|write|generate|implement)\b.{0,40}"
    r"\b(codice|funzione|script|classe|metodo|test|code|function|class|query)\b",
    re.I,
)


def repeats(text: str) -> bool:
    """Il modello gira in tondo: la stessa riga (non vuota, non corta) tre volte o più."""
    # Il codice ripete righe in modo legittimo (tre <input> uguali, elenchi di parametri): si
    # guarda solo la prosa, fuori dai blocchi di codice.
    prose = re.sub(r"```.*?(```|\Z)", "", text, flags=re.S)
    lines = [ln.strip() for ln in prose.splitlines() if len(ln.strip()) > 20]
    return any(lines.count(ln) >= 3 for ln in set(lines))


def answer_problem(
    answer: str, request: str, *, used_tools: bool, in_workspace: bool, in_team: bool = False
) -> str | None:
    """Motivo per non accettare una risposta finale, se c'è (euristiche economiche). Al tavolo
    (`in_team`) il codice sta nelle proposte, non nella risposta: lì non si pretende (visto dal
    vivo: revisioni giuste rifatte da capo perché senza un blocco di codice)."""
    text = answer.strip()
    if REFUSAL.search(text[:200]):
        return "la risposta è un rifiuto o un «non so»"
    if len(text) < 2:
        return "risposta vuota"
    if TOOL_CALL_LEAK.search(text):
        return "ha scritto una chiamata di strumento invece di eseguirla"
    if repeats(text):
        return "la risposta si ripete in loop"
    if PLACEHOLDER.search(text):
        return "la risposta contiene segnaposto da completare"
    if not in_team and CODE_REQUEST.search(request) and "```" not in text and "    " not in text:
        return "era stato chiesto del codice e la risposta non ne contiene"
    if (
        in_workspace
        and not used_tools
        and re.search(
            r"\b(file|codice|funzion\w*|classe|modulo|riga|code|function|bug)\b", request, re.I
        )
    ):
        return "ha risposto sul codice senza leggere nessun file"
    return None


JUDGE_SYSTEM = (
    "You check answers. Given a request and an answer, reply with exactly one line: "
    "'YES' if the answer correctly and fully addresses the request, otherwise "
    "'NO: <short reason>'. Do not add anything else."
)


def judge_messages(request: str, answer: str) -> list[ChatMessage]:
    return [
        ChatMessage("system", JUDGE_SYSTEM),
        ChatMessage("user", f"REQUEST:\n{request[:6000]}\n\nANSWER:\n{answer[:8000]}"),
    ]


def parse_verdict(text: str) -> str | None:
    """None se la risposta va bene, altrimenti il motivo dato dal verificatore."""
    line = text.strip().splitlines()[0].strip() if text.strip() else ""
    if line.upper().startswith("NO"):
        return line[2:].lstrip(" :—-") or "giudicata insufficiente"
    return None


# --- passaggio al gradino successivo -----------------------------------------------------


# Le modifiche non riuscite non sono fatti: il modello successivo le ricopiava identiche
# (visto dal vivo: ornith, mimo e bonsai con la stessa chiamata inventata, tre volte a testa).
EDIT_CALLS = ("propose_edit", "create_file", "propose_patch")


def clean_handoff(
    messages: Sequence[ChatMessage],
    turn_start: int,
    failed: str,
    reason: str,
    withdrawn: Mapping[str, str] | None = None,
) -> list[ChatMessage]:
    """Storia per il modello successivo: tutto fino alla domanda, poi dei tentativi falliti
    solo le chiamate agli strumenti e i loro risultati (fatti utili), senza i testi e i
    ragionamenti del modello che non ce l'ha fatta, più una nota su cosa è successo.
    Le chiamate di modifica fallite si tolgono, con il loro errore.
    `withdrawn` (id chiamata → file) sono le proposte ritirate: si tolgono anche quelle, e le
    letture di quei file, che potevano mostrarli modificati."""
    kept = list(messages[:turn_start])
    dropped = {
        m.tool_call_id
        for m in messages[turn_start:]
        if m.role == "tool" and m.tool_name in EDIT_CALLS and m.tool_call_id
        and m.content.startswith("ERRORE:")
    }  # fmt: skip
    failed_any = bool(dropped)
    if withdrawn:
        paths = set(withdrawn.values())
        dropped |= set(withdrawn)
        for m in messages[turn_start:]:
            for c in m.tool_calls:
                asked = str(c.arguments.get("path") or "").removeprefix("./")
                if c.name == "read_file" and any(
                    asked == p or asked.endswith(f"/{p}") for p in paths
                ):
                    dropped.add(c.id)
    for m in messages[turn_start:]:
        if m.role == "tool":
            if m.tool_call_id not in dropped:
                kept.append(m)
        elif m.role == "assistant" and m.tool_calls:
            # Gli appunti di lavoro (runtime/checkpoint) restano: sono fatti, non il racconto.
            notes = m.content if m.content.startswith("Appunti del lavoro fatto finora") else ""
            calls = tuple(c for c in m.tool_calls if c.id not in dropped)
            if calls or notes:
                kept.append(ChatMessage("assistant", notes, tool_calls=calls))
    failed_edits = (
        " Its failed edit attempts were removed: before editing, read the exact lines of the "
        "file again."
        if failed_any
        else ""
    )
    if withdrawn:
        failed_edits += (
            " The changes it had proposed were withdrawn: these files are back to how they were "
            f"before it started ({', '.join(sorted(set(withdrawn.values())))}). Read them again "
            "and make the changes yourself."
        )
    kept.append(
        ChatMessage(
            "system",
            f"Note from the orchestrator: a previous model ({failed}) could not complete this "
            f"request ({reason}). The tool results above are reliable; reuse them instead of "
            "repeating the same calls, then answer the user's latest message." + failed_edits,
        )
    )
    return kept
