"""Titoli brevi per i lavori del tavolo, da leggere a colpo d'occhio nella cronologia.

Le richieste sono lunghe e iniziano tutte allo stesso modo. Un modello locale le riassume in poche
parole, in coda (quando la GPU è libera); il titolo resta in `state["title"]`. Finché non c'è, si
mostra l'inizio della richiesta.
"""

import asyncio
import logging
import re

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agents.language import detect_language
from app.db.models import TeamRun
from app.llm.base import ChatMessage, ModelProvider, ProviderError, TextDelta
from app.services.chat.image_prompt import choose_model

log = logging.getLogger(__name__)

JOB = "run_titles"
# Quanti lavori, dal più recente: la cronologia non ne mostra di più vecchi.
RECENT = 30
TIMEOUT_S = 60
NUM_CTX = 4096
MAX_CHARS = 60

SYSTEM = """Dai un titolo brevissimo, in italiano, a una richiesta di lavoro.
Da 3 a 6 parole: la cosa che cambia, non la spiegazione. Niente punto finale, niente virgolette,
niente «Richiesta di». Rispondi solo con il titolo.

Richiesta: In questo plugin è scritto fisso l'id del prodotto, bisogna renderlo dinamico con la
possibilità di impostarlo nella sezione amministrativa
Titolo: ID prodotto impostabile dall'amministrazione

Richiesta: Nella parte amministrativa invece di un campo libero va selezionato il prodotto dalla
lista di WooCommerce
Titolo: Selettore dei prodotti WooCommerce"""


def clean(text: str) -> str:
    """La prima riga, senza ragionamento, virgolette, punto finale e «Titolo:»."""
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip()
    line = next((part.strip() for part in text.splitlines() if part.strip()), "")
    line = re.sub(r"^titolo\s*:\s*", "", line, flags=re.I).strip(" \"'«»*#.")
    if len(line) <= MAX_CHARS:
        return line
    return line[:MAX_CHARS].rsplit(" ", 1)[0].rstrip(" ,;:") + "…"


async def _ask(provider: ModelProvider, model: str, request: str) -> str:
    # Una richiesta in inglese vuole il titolo in inglese, anche se gli esempi sono in italiano.
    language = detect_language(request)
    system = (
        SYSTEM if language in (None, "Italian") else SYSTEM.replace("in italiano", f"in {language}")
    )
    messages = [ChatMessage("system", system), ChatMessage("user", f"Richiesta: {request[:1500]}")]
    parts: list[str] = []
    async with asyncio.timeout(TIMEOUT_S):
        async for event in provider.chat_stream(model, messages, think=False, num_ctx=NUM_CTX):
            if isinstance(event, TextDelta):
                parts.append(event.text)
    return clean("".join(parts))


async def fill(sessionmaker: async_sessionmaker[AsyncSession], provider: ModelProvider) -> int:
    """Dà un titolo ai lavori recenti che non ce l'hanno. Le richieste uguali si chiedono una
    volta sola. Restituisce quanti ne ha scritti."""
    async with sessionmaker() as session:
        runs = list(
            await session.scalars(
                select(TeamRun)
                .where(TeamRun.status.in_(("done", "error")))
                .order_by(TeamRun.created_at.desc())
                .limit(RECENT)
            )
        )
    known = {r.request: title for r in runs if (title := (r.state or {}).get("title"))}
    missing = [r for r in runs if not (r.state or {}).get("title")]
    if not missing:
        return 0
    model = choose_model(await provider.list_models())
    if model is None:
        return 0
    written = 0
    for run in missing:
        title = known.get(run.request)
        if not title:
            try:
                title = await _ask(provider, model, run.request)
            except (ProviderError, TimeoutError) as exc:
                log.warning("Titoli dei lavori non scritti con %s: %s", model, exc)
                break
        if not title:
            continue
        known[run.request] = title
        async with sessionmaker() as session:
            stored = await session.get(TeamRun, run.id)
            if stored is None:
                continue
            stored.state = {**(stored.state or {}), "title": title}
            await session.commit()
        written += 1
    return written
