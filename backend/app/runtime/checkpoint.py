"""Appunti di lavoro: quando la conversazione di un agente non sta più nel contesto, la parte
vecchia (letture, ricerche, risultati) diventa appunti scritti dal modello, e si riparte da lì.

Il modello non ha memoria tra una chiamata e l'altra: a ogni passo deve ricevere tutto. Per non
perdere quello che ha letto (l'accorciamento lo toglie e basta), la parte vecchia si divide in
pezzi che stanno nel contesto e il modello aggiorna gli appunti pezzo per pezzo: richiesta,
appunti fin qui, pezzo nuovo → appunti nuovi. Poi la conversazione riparte con la richiesta, gli
appunti e gli ultimi passi interi. Come un collega che a fine giornata si scrive dove è arrivato.
"""

import re
from collections.abc import Sequence
from dataclasses import replace

from app.agents.routing import CHARS_PER_TOKEN
from app.llm.base import ChatMessage, ModelProvider, TextDelta

KEEP_RECENT = 6  # ultimi messaggi che restano interi (il lavoro in corso)
MIN_OLD_TOOLS = 4  # sotto, gli appunti non valgono la chiamata in più
RESULT_CHARS = 8_000  # di ogni risultato vecchio, negli appunti entra al massimo questo
NOTES_TOKENS = 1_500  # spazio per gli appunti che il modello scrive
NOTES_HEADER = "Appunti del lavoro fatto finora (li ho scritti io per non perdere il filo):\n"

NOTES_SYSTEM = (
    "Ti vengono mostrati dei file letti e dei risultati di ricerca. Scrivi cosa contengono di "
    "utile per il compito indicato: funzioni, variabili, calcoli, dove sta cosa, con percorsi e "
    "numeri di riga. Solo quello che vedi nel testo mostrato; niente modifiche, niente piani, "
    "niente consegna. Usa una sola sezione:\n## Contenuto\n- <file:righe> — cosa contiene\n"
    "Al massimo 30 righe."
)
# Dopo queste righe il modello sta copiando una consegna o inventando modifiche: si taglia.
INVENTED = re.compile(
    r"^\s*(#+\s*(consegna|proposto|fatto|verifiche|da fare)\b|[-*]\s*\**(fatto|verifiche)\**\s*:)",
    re.I | re.M,
)
EDIT_TOOLS = {"propose_edit", "create_file", "propose_patch", "withdraw_edit"}


def facts(old: Sequence[ChatMessage]) -> tuple[list[str], list[str], list[str]]:
    """Dal codice, non dal modello: file letti (con le righe), ricerche e modifiche proposte
    davvero (chiamata riuscita), dalle chiamate agli strumenti e dai loro risultati."""
    results = {m.tool_call_id: m.content for m in old if m.role == "tool" and m.tool_call_id}
    reads: dict[str, list[str]] = {}
    searches: list[str] = []
    proposed: list[str] = []
    for message in old:
        for call in message.tool_calls:
            args = call.arguments
            result = results.get(call.id, "")
            failed = result.startswith("ERRORE")
            if call.name == "read_file" and args.get("path"):
                span = (f"{args.get('start_line')}-{args.get('end_line')}"
                        if args.get("start_line") else "tutto")  # fmt: skip
                reads.setdefault(str(args["path"]), []).append(span)
            elif call.name in ("search", "semantic_search") and args.get("query"):
                first = result.strip().splitlines()[0][:120] if result.strip() else ""
                searches.append(f"«{args['query']}» → {first}")
            elif call.name in EDIT_TOOLS and args.get("path") and not failed:
                proposed.append(f"{call.name} su {args['path']}")
    read_lines = [
        f"{path} (righe {', '.join(dict.fromkeys(spans))})" for path, spans in reads.items()
    ]
    return read_lines, searches[-12:], proposed


def task_of(request: str) -> str:
    """Il compito dell'agente, senza il lavoro dei colleghi (che il modello ricopierebbe)."""
    if "Il tuo compito:" in request:
        return request.split("Il tuo compito:", 1)[1].strip()[:2_000]
    return request[:2_000]


def split(
    messages: Sequence[ChatMessage], turn_start: int
) -> tuple[list[ChatMessage], list[ChatMessage], list[ChatMessage]] | None:
    """(prima della domanda, parte vecchia del lavoro, ultimi passi) o None se non conviene.
    Gli ultimi passi partono da un messaggio dell'assistente, così ogni risultato resta dopo la
    sua chiamata."""
    work = list(messages[turn_start:])
    cut = max(0, len(work) - KEEP_RECENT)
    while cut < len(work) and work[cut].role != "assistant":
        cut += 1
    old, recent = work[:cut], work[cut:]
    if sum(m.role == "tool" for m in old) < MIN_OLD_TOOLS or not recent:
        return None
    return list(messages[:turn_start]), old, recent


def blocks(old: Sequence[ChatMessage]) -> list[str]:
    """La parte vecchia come testo: chiamata e risultato, appunti già scritti compresi."""
    out: list[str] = []
    for message in old:
        if message.role == "assistant":
            if message.content.strip():
                out.append(message.content.strip())
            for call in message.tool_calls:
                args = ", ".join(f"{k}={v!r}" for k, v in call.arguments.items())
                out.append(f"→ {call.name}({args[:300]})")
        elif message.role == "tool":
            text = message.content
            if len(text) > RESULT_CHARS:
                text = text[:RESULT_CHARS] + "\n[… risultato più lungo, tagliato qui]"
            out.append(f"Risultato:\n{text}")
    return out


def pieces(items: Sequence[str], max_chars: int) -> list[str]:
    """I blocchi raggruppati in pezzi di al massimo `max_chars` (un blocco più lungo resta da
    solo, tagliato)."""
    out: list[str] = []
    current: list[str] = []
    size = 0
    for item in items:
        item = item[:max_chars]
        if current and size + len(item) > max_chars:
            out.append("\n\n".join(current))
            current, size = [], 0
        current.append(item)
        size += len(item) + 2
    if current:
        out.append("\n\n".join(current))
    return out


def request_of(head: Sequence[ChatMessage]) -> str:
    return next((m.content for m in reversed(head) if m.role == "user"), "")


async def write_notes(
    provider: ModelProvider,
    model: str,
    think: bool | None,
    request: str,
    old: Sequence[ChatMessage],
    context: int,
) -> tuple[str, int]:
    """Appunti della parte vecchia. I fatti (letto, cercato, proposto) li scrive il codice; il
    modello, pezzo per pezzo, solo cosa contengono i file letti (visto dal vivo: un modello
    piccolo inventava modifiche e ricopiava la consegna dei colleghi). Ritorna (appunti, pezzi)."""
    task = task_of(request)
    room = context - NOTES_TOKENS * 2 - int(len(task) / CHARS_PER_TOKEN) - 1_000
    max_chars = max(4_000, int(room * CHARS_PER_TOKEN * 0.8))
    content = ""
    parts = pieces(blocks(old), max_chars)
    for number, piece in enumerate(parts, 1):
        user = "\n\n".join(filter(None, [
            f"Il compito (da fare):\n{task}",
            f"Contenuto annotato finora:\n{content}" if content else "",
            f"File letti e risultati (parte {number} di {len(parts)}):\n{piece}",
            "Scrivi la sezione «## Contenuto» aggiornata.",
        ]))  # fmt: skip
        text: list[str] = []
        async for event in provider.chat_stream(
            model, [ChatMessage("system", NOTES_SYSTEM), ChatMessage("user", user)],
            think=False if think else think, num_ctx=context,
        ):  # fmt: skip
            if isinstance(event, TextDelta):
                text.append(event.text)
        written = "".join(text).strip()
        if cut := INVENTED.search(written):
            written = written[: cut.start()].strip()
        content = written or content
    reads, searches, proposed = facts(old)
    notes = "\n".join([
        "## Letto (dalle chiamate)", *(f"- {r}" for r in reads or ["niente"]),
        *(["## Cercato", *(f"- {q}" for q in searches)] if searches else []),
        "## Modifiche proposte finora (dalle chiamate riuscite)",
        *(f"- {p}" for p in proposed or ["nessuna"]),
        content if content.lstrip().startswith("##") else f"## Contenuto\n{content}",
    ])  # fmt: skip
    return notes, len(parts)


def rebuild(
    head: Sequence[ChatMessage], notes: str, recent: Sequence[ChatMessage]
) -> list[ChatMessage]:
    """Richiesta, appunti e ultimi passi. Gli appunti stanno nel primo messaggio
    dell'assistente degli ultimi passi (niente due messaggi dell'assistente di fila)."""
    first, *rest = recent
    content = f"{NOTES_HEADER}{notes}" + (f"\n\n{first.content}" if first.content else "")
    return [*head, replace(first, content=content), *rest]
