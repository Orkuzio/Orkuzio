"""Scrittura ibrida: il modello capace decide, quello locale scrive.

Per un compito di modifica del codice:
1. si trovano in automatico i pezzi di codice pertinenti (`orchestration/code_context.py`);
2. l'«architetto» (il modello più capace permesso: cloud se l'utente l'ha consentito, se no il
   locale più alto) divide il lavoro in modifiche piccole, con le righe da sostituire;
3. lo «scrittore» locale le esegue una alla volta, ognuna partendo pulito: vede solo il pezzo da
   cambiare e le istruzioni. I file PHP si controllano subito con `php -l`;
4. quello che lo scrittore non riesce a fare lo scrive l'architetto: solo quel pezzo;
5. l'architetto rilegge il diff e corregge gli errori veri (ogni correzione passa `php -l`).

Provato dal vivo: un lavoro che con la scala dei modelli locali durava 20 minuti e finiva da
correggere, così passa test e prova WordPress in circa un minuto, con un decimo dei token cloud.

Se qualcosa non va prima della prima modifica (piano illeggibile, nessun file) si restituisce
None e il compito si esegue nel modo di sempre.
"""

import asyncio
import json
import logging
import re
import time
import uuid
from collections import Counter
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from fastapi.sse import ServerSentEvent
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agents.auto import AUTO, Rung
from app.db.models import AppSetting, Workspace
from app.llm.base import (
    ChatMessage,
    ModelInfo,
    ModelProvider,
    ProviderError,
    TextDelta,
    ToolCall,
    Usage,
)
from app.llm.cli_agent import EFFORT
from app.orchestration import code_context
from app.runtime import model_health
from app.runtime.run import AgentResult
from app.sandbox import runner as sandbox
from app.services import writer_policy
from app.services.chat.persistence import _assistant_row, _save_message
from app.services.chat.prepare import PreparedChat, resolve_ladder
from app.services.chat.prompts import TOOL_PREVIEW_CHARS
from app.services.chat.tools import _execute_tool, offered_tools
from app.services.proposals import (
    REPEATS_ALLOWED,
    ProposalError,
    replace_lines,
    replace_once,
    unified_diff,
)
from app.workspace.sandbox import resolve_in_workspace

log = logging.getLogger(__name__)

SETTING_KEY = "hybrid_writing"
DEFAULT_CTX = 32_768
MAX_EDITS = 12
WRITER_ATTEMPTS = 2
AROUND_LINES = 15
COPIED_LINES = 4  # meno righe uguali a quelle vicine possono essere un caso
DIFF_CHARS = 40_000
LINT_TIMEOUT_S = 60
# Un piano o una rilettura richiedono meno di un minuto: oltre, il modello è bloccato (visto dal
# vivo: Claude Code muto per 10 minuti sulla rilettura).
MODEL_TIMEOUT_S = 180
# Ragionamento chiesto a Claude: più di metà dei suoi token andava lì (visto dal vivo: 4.300
# token per un piano di 1.800).
PLAN_EFFORT = "medium"
REVIEW_EFFORT = "low"
PIECE_EFFORT = "low"  # scrivere il singolo pezzo che il modello locale non ha saputo fare
# La richiesta chiede una revisione: quella non si salta.
WANTS_REVIEW = re.compile(r"\b(rivedi|rivedere|revisione|revisiona|review)\b", re.I)
# La richiesta mette un vincolo o tocca la validazione dell'input («non si può», «almeno», «solo
# spazi», «data non valida»): i test del progetto di rado lo coprono già, quindi la revisione si fa.
CONSTRAINT = re.compile(
    r"\b(non\s+(si\s+)?(può|possa|deve|devono|dev'essere)|mai|almeno|al\s+massimo|minimo|massimo"
    r"|spazi|vuot[oaie]|valid\w*|convalid\w*|rifiut\w*|viet\w*|impedi\w*|obbligatori\w*"
    r"|duplicat\w*|formato)\b",
    re.I,
)
# File di test (qualunque linguaggio). Se cambiano solo questi e la richiesta non chiede test, la
# revisione si fa: visto dal vivo (benchmark del 16 dicembre, angular-2) chi scrive aveva letto il
# difetto come la regola e aggiunto un test che lo fissa, con le prove che passavano.
TEST_PATH = re.compile(
    r"(?:^|/)(?:tests?|__tests__|spec)/|[._-](?:test|spec)\.\w+$|Test\.\w+$|(?:^|/)test_[^/]+$"
)
ASKS_TESTS = re.compile(r"\b(test|prov[ae])\w*", re.I)
# Righe di un test che non dicono come deve comportarsi il codice: import e sole parentesi.
NOT_A_CHECK = re.compile(r"^(?:import|from|use|using|require|#include|export)\b|require\(|^\W*$")

Forward = Callable[[ServerSentEvent], Awaitable[None]]

PLAN_SYSTEM = """Sei l'architetto: un modello locale piccolo scriverà il codice al posto tuo, una
modifica alla volta, vedendo SOLO il pezzo di file da cambiare e le tue istruzioni.
Rispondi solo con un JSON:
{"contratto": "nomi esatti condivisi tra le modifiche: opzioni, metodi con firma, chiavi",
 "modifiche": [{"file": "percorso", "inizio": 10, "fine": 14, "istruzioni": "..."},
               {"file": "percorso/nuovo", "nuovo": true, "istruzioni": "..."}]}
Regole:
- inizio..fine sono le righe del file ORIGINALE che verranno sostituite (comprese). Per
  inserire, prendi la riga accanto e di' di mantenerla. Intervalli dello stesso file mai
  sovrapposti.
- Ogni modifica piccola (meglio sotto le 30 righe), con istruzioni precise e autosufficienti.
- Non scrivere tu il codice: istruzioni brevi, con solo le righe indispensabili (una firma,
  il nome di un hook).
- Se ci sono test, aggiornali; se girano senza il framework, le funzioni nuove vanno simulate.
- Una richiesta che descrive un comportamento («chi resta 7 giorni non ha lo sconto») di solito
  segnala un difetto: prima di concludere che il codice è già giusto confrontala con README,
  documentazione e test, e correggi il codice, non fissare il difetto con un test.
- Il compito lo scrive un coordinatore che può aver frainteso: se contraddice il README, valgono
  la richiesta originale e il README. Solo se la richiesta originale chiede apertamente di
  cambiare una regola («porta lo sconto a 10 giorni») la regola nuova vale più del README.
- Il README serve solo a capire la richiesta. Se il codice se ne discosta in altri punti, che la
  richiesta non nomina, NON correggerli: scrivili alla fine del contratto con «Fuori richiesta:».
- Se il compito non richiede modifiche ai file rispondi {"modifiche": []}."""

WRITER_SYSTEM = "Sei un programmatore preciso. Rispondi solo con un blocco di codice."

REVIEW_SYSTEM = """Rivedi il diff scritto da un modello locale piccolo: correggi SOLO gli errori
veri (funzioni inventate, logica sbagliata, sicurezza, pezzi mancanti), non lo stile.
Confronta il diff con ogni modifica richiesta: se una manca, o al suo posto c'è la copia di un'altra
parte, scrivi quello che era richiesto al posto della copia; non limitarti a cancellarla.
Rispondi solo con un JSON, con la lista vuota se va tutto bene:
{"correzioni": [{"file": "percorso", "cerca": "testo esatto, unico nel file",
"sostituisci": "testo nuovo"}]}"""


@dataclass(frozen=True)
class Roles:
    architects: list[Rung]  # dal più capace: i successivi sono di riserva
    writer: Rung


@dataclass(frozen=True)
class Edit:
    file: str
    instructions: str
    start: int = 0
    end: int = 0
    new: bool = False

    @property
    def where(self) -> str:
        return "nuovo file" if self.new else f"righe {self.start}-{self.end}"


async def enabled(session: AsyncSession) -> bool:
    setting = await session.get(AppSetting, SETTING_KEY)
    return setting is not None and setting.value is True


def choose_roles(
    ladder: list[Rung], preferred_writer: str | None = None, excluded: list[str] | None = None
) -> Roles | None:
    """`ladder`: la scala permessa, dal più leggero al più forte. Serve uno scrittore locale e un
    architetto diverso da lui."""
    local = [r for r in ladder if not r.remote and "tools" in r.capabilities]
    local = writer_policy.allowed(local, excluded or [])
    if not local:
        return None
    writer = next((r for r in local if r.model == preferred_writer), local[0])
    architects = [r for r in reversed(ladder) if r.model != writer.model]
    return Roles(architects, writer) if architects else None


async def roles_for(
    session: AsyncSession,
    models: list[ModelInfo],
    workspace: Workspace,
    *,
    preferred_writer: str | None,
    cloud_allowed: bool,
    normalize: Callable[[str], str],
) -> Roles | None:
    """Chi pianifica e chi scrive, dalla scala Auto intera (non da quella del compito, che può
    essere già salita in cima). None se la scrittura ibrida è spenta o non si può fare."""
    if not await enabled(session):
        return None
    ladder = await resolve_ladder(
        session, AUTO, models, workspace, normalize=normalize, needs_tools=True
    )
    if not cloud_allowed:
        ladder = [r for r in ladder if not r.remote]
    ladder = [r for r in ladder if model_health.blocked(r.model) is None]
    excluded = (await writer_policy.load(session)).excluded
    return choose_roles(ladder, normalize(preferred_writer) if preferred_writer else None, excluded)


def rewritten_tests(root: str, overlay: dict[str, str] | None) -> list[str]:
    """File di test che c'erano già e a cui il lavoro toglie o cambia qualche riga. Un test
    esistente dice come il progetto deve comportarsi: riscriverlo fa passare anche una regola
    sbagliata (visto dal vivo, benchmark del 25 dicembre, angular-2). Aggiungerne non conta."""

    def checks(text: str) -> Counter[str]:
        lines = (line.strip().replace("'", '"') for line in text.splitlines())
        return Counter(line for line in lines if not NOT_A_CHECK.search(line))

    found = []
    for path, content in (overlay or {}).items():
        if not TEST_PATH.search(path):
            continue
        try:
            target = resolve_in_workspace(root, path, must_exist=False)
            before = target.read_text(encoding="utf-8", errors="replace")
        except (OSError, ValueError):
            continue  # file nuovo o illeggibile
        if checks(before) - checks(content):
            found.append(path)
    return sorted(found)


def review_not_needed(
    request: str,
    authors: list[dict[str, Any] | None],
    checks: list[bool],
    behaviour: bool,
    changed: list[str] | None = None,
    rewritten: list[str] | None = None,
) -> str | None:
    """Il testo che sostituisce la revisione del tavolo quando sarebbe un secondo controllo dello
    stesso codice: ogni autore ha già avuto la rilettura in cloud, e le prove passano — almeno una
    che esegue davvero il codice (`behaviour`: test del progetto o WordPress; la sola sintassi non
    basta). Non si salta se la richiesta mette un vincolo o tocca la validazione (`CONSTRAINT`):
    lì i test passano spesso senza coprire la richiesta. Né quando cambiano solo file di test
    (`changed`) o il lavoro riscrive test che c'erano già (`rewritten`) e la richiesta non ne
    chiede. None: la revisione si fa."""
    if (
        WANTS_REVIEW.search(request)
        or CONSTRAINT.search(request)
        or not authors
        or not behaviour
        or not all(checks)
    ):
        return None
    if not all(stats and stats.get("reread") for stats in authors):
        return None
    only_tests = bool(changed) and all(TEST_PATH.search(p) for p in changed or [])
    if (only_tests or rewritten) and not ASKS_TESTS.search(request):
        return None
    return (
        "Revisione del modello saltata per risparmiare token: il codice è già stato riletto "
        "durante la scrittura e le prove automatiche passano.\n\nESITO: OK"
    )


def _json_in(text: str) -> Any:
    return json.loads(text[text.index("{") : text.rindex("}") + 1])


def parse_plan(text: str) -> tuple[str, list[Edit]]:
    """(contratto, modifiche) dalla risposta dell'architetto; ValueError se non si legge. Le
    modifiche senza righe sensate o sovrapposte a una precedente si scartano."""
    data = _json_in(text)
    if not isinstance(data, dict) or not isinstance(data.get("modifiche"), list):
        raise ValueError("piano senza l'elenco delle modifiche")
    edits: list[Edit] = []
    for raw in data["modifiche"][:MAX_EDITS]:
        if not isinstance(raw, dict):
            continue
        path = str(raw.get("file") or "").strip().removeprefix("./")
        instructions = str(raw.get("istruzioni") or "").strip()
        if not path or not instructions:
            continue
        if raw.get("nuovo"):
            edits.append(Edit(path, instructions, new=True))
            continue
        try:
            start, end = int(raw["inizio"]), int(raw.get("fine") or raw["inizio"])
        except (KeyError, TypeError, ValueError):
            continue
        overlapping = any(
            e.file == path and not e.new and start <= e.end and end >= e.start for e in edits
        )
        if 1 <= start <= end and not overlapping:
            edits.append(Edit(path, instructions, start, end))
    # Dal fondo di ogni file: così i numeri di riga delle altre restano validi.
    edits.sort(key=lambda e: (e.file, -e.start))
    return str(data.get("contratto") or ""), edits


def code_block(text: str) -> str | None:
    match = re.search(r"```[\w+-]*\n(.*?)\n?```", text, re.S)
    return match.group(1) if match else None


def writer_prompt(edit: Edit, contract: str, content: str) -> str:
    if edit.new:
        return (
            f"Crea il file {edit.file}.\n\nContratto:\n{contract}\n\n"
            f"Istruzioni:\n{edit.instructions}\n\nRispondi solo con un blocco di codice con il "
            "file completo."
        )
    lines = content.replace("\r\n", "\n").split("\n")
    before = "\n".join(lines[max(0, edit.start - 1 - AROUND_LINES) : edit.start - 1])
    block = "\n".join(lines[edit.start - 1 : edit.end])
    after = "\n".join(lines[edit.end : edit.end + AROUND_LINES])
    return (
        f"File {edit.file}.\n\nContratto:\n{contract}\n\nPrima (NON riscrivere):\n"
        f"```\n{before}\n```\nPEZZO DA SOSTITUIRE:\n```\n{block}\n```\nDopo (NON riscrivere):\n"
        f"```\n{after}\n```\nIstruzioni:\n{edit.instructions}\n\nRispondi solo con un blocco di "
        "codice: il nuovo testo che sostituisce il PEZZO, senza le righe di prima e dopo."
    )


def requested(edits: list[Edit], contract: str) -> str:
    """Le modifiche chieste allo scrittore, da confrontare con il diff nella rilettura."""
    ordered = sorted(edits, key=lambda e: (e.file, e.start))
    listed = "\n".join(f"- {e.file} ({e.where}): {e.instructions}" for e in ordered)
    return f"Contratto:\n{contract}\n\nModifiche richieste (righe del file di prima):\n{listed}"


def copies_neighbours(edit: Edit, content: str, code: str) -> bool:
    """Il testo scritto è solo la copia di righe vicine al pezzo, che restano nel file: la modifica
    richiesta non c'è. Visto dal vivo (benchmark del 24 dicembre, park-8): al posto di un test lo
    scrittore ha ricopiato i due successivi."""

    def meaningful(lines: list[str]) -> list[str]:
        return [line.strip() for line in lines if line.strip()]

    lines = content.replace("\r\n", "\n").split("\n")
    written = meaningful(code.split("\n"))
    size = len(written)
    if edit.new or size < COPIED_LINES or written == meaningful(lines[edit.start - 1 : edit.end]):
        return False
    around = (
        meaningful(lines[max(0, edit.start - 1 - AROUND_LINES) : edit.start - 1]),
        meaningful(lines[edit.end : edit.end + AROUND_LINES]),
    )
    return any(
        near[i : i + size] == written for near in around for i in range(len(near) - size + 1)
    )


def fit_to_file(edit: Edit, content: str) -> tuple[Edit, bool]:
    """(modifica con le righe dentro il file, va aggiunta in fondo?). Si perdona solo una riga
    oltre la fine: contare anche l'a capo finale è l'errore tipico; oltre, i numeri sono
    sbagliati davvero e decide il controllo di sempre."""
    lines = content.replace("\r\n", "\n").split("\n")
    total = len(lines) - (lines[-1] == "")
    if edit.new or not total or edit.end != total + 1:
        return edit, False
    return (edit, True) if edit.start > total else (replace(edit, end=total), False)


@dataclass
class _Session:
    """Una scrittura ibrida in corso: modelli, consumi e cosa è stato proposto."""

    provider: ModelProvider
    sessionmaker: async_sessionmaker[AsyncSession]
    prepared: PreparedChat
    roles: Roles
    num_ctx: int
    forward: Forward
    proposals: list[str] = field(default_factory=list)
    tools: list[dict[str, Any]] = field(default_factory=list)
    changed: list[str] = field(default_factory=list)
    # Token per ruolo: quelli remoti si pagano, quelli locali no.
    paid_in: int = 0
    paid_out: int = 0
    local_in: int = 0
    local_out: int = 0
    cost: float = 0.0
    # Il diff è stato riletto da un modello cloud e non è rimasto niente di irrisolto.
    reread: bool = False

    @property
    def root(self) -> str:
        assert self.prepared.workspace_root
        return self.prepared.workspace_root

    async def note(self, text: str) -> None:
        await self.forward(ServerSentEvent(event="notice", data={"text": text}))

    async def ask(self, rung: Rung, system: str, prompt: str, effort: str | None = None) -> str:
        messages = [ChatMessage("system", system), ChatMessage("user", prompt)]
        parts: list[str] = []
        usage: Usage | None = None
        previous = EFFORT.set(effort)
        try:
            async with asyncio.timeout(MODEL_TIMEOUT_S):
                async for event in self.provider.chat_stream(
                    rung.model, messages, think=False if rung.think is not None else None,
                    num_ctx=None if rung.remote else self.num_ctx,
                ):  # fmt: skip
                    if isinstance(event, TextDelta):
                        parts.append(event.text)
                    elif isinstance(event, Usage):
                        usage = event
        except TimeoutError as exc:
            raise ProviderError(f"nessuna risposta in {MODEL_TIMEOUT_S} s") from exc
        finally:
            EFFORT.reset(previous)
        if usage and rung.remote:
            self.paid_in += usage.tokens_in or 0
            self.paid_out += usage.tokens_out or 0
            self.cost += usage.cost_usd or rung.cost(usage.tokens_in, usage.tokens_out) or 0
        elif usage:
            self.local_in += usage.tokens_in or 0
            self.local_out += usage.tokens_out or 0
        text = "".join(parts)
        # Nel registro della conversazione: si vede chi ha scritto cosa e quanto è costato.
        await _save_message(
            self.sessionmaker, _assistant_row(self.prepared, rung.model, text, [], usage)
        )
        return text

    async def ask_architect(self, system: str, prompt: str, effort: str) -> str:
        """Il primo architetto che risponde; ProviderError se nessuno risponde."""
        error = "nessun modello disponibile"
        for rung in self.roles.architects:
            try:
                return await self.ask(rung, system, prompt, effort)
            except ProviderError as exc:
                error = str(exc)
                await self.note(f"{rung.label} non risponde ({error[:120]}): passo al successivo.")
        raise ProviderError(error)

    def content(self, path: str) -> str | None:
        """Il file com'è con le modifiche in sospeso; None se non esiste."""
        overlay = self.prepared.overlay or {}
        if path in overlay:
            return overlay[path]
        target = resolve_in_workspace(self.root, path, must_exist=False)
        return target.read_bytes().decode("utf-8", errors="replace") if target.is_file() else None

    async def syntax_error(self, path: str, candidate: str) -> str | None:
        """`php -l` sul file come diventerebbe; None se va bene o non si può controllare."""
        if not path.endswith(".php") or not await asyncio.to_thread(sandbox.docker_available):
            return None
        result = await sandbox.run(
            str(self.prepared.workspace_id), self.root, ["php", "-l", path],
            overlay={**(self.prepared.overlay or {}), path: candidate}, limit_s=LINT_TIMEOUT_S,
        )  # fmt: skip
        return None if result.exit_code == 0 else result.output.strip()[:400]

    async def propose(self, model: str, name: str, arguments: dict[str, Any]) -> str | None:
        """Una modifica passa dagli stessi strumenti (e controlli) di sempre; restituisce
        l'errore, o None se la proposta è stata creata."""
        call = ToolCall(f"hybrid-{uuid.uuid4().hex[:12]}", name, arguments)
        await _save_message(
            self.sessionmaker, _assistant_row(self.prepared, model, "", [call], None)
        )
        await self.forward(ServerSentEvent(event="tool_call", data={
            "id": call.id, "name": name, "arguments": arguments,
        }))  # fmt: skip
        result, proposal = await _execute_tool(self.sessionmaker, self.prepared, call)
        self.tools.append({"name": name, "ok": not result.is_error, "status": None})
        await self.forward(ServerSentEvent(event="tool_result", data={
            "id": call.id, "name": name, "ok": not result.is_error, "display": result.display,
            "preview": result.for_model()[:TOOL_PREVIEW_CHARS],
        }))  # fmt: skip
        if proposal is None:
            return result.for_model()[:400]
        self.proposals.append(str(proposal.id))
        if proposal.path not in self.changed:
            self.changed.append(proposal.path)
        await self.forward(ServerSentEvent(event="proposal", data=proposal.model_dump(mode="json")))
        return None

    async def try_edit(self, rung: Rung, edit: Edit, contract: str, attempts: int) -> str | None:
        """Fa scrivere la modifica a `rung`; restituisce l'ultimo errore, o None se è fatta."""
        content = self.content(edit.file)
        if edit.new and content is not None:
            return "il file esiste già"
        if not edit.new and content is None:
            return "il file non esiste"
        edit, append = fit_to_file(edit, content or "")
        prompt = writer_prompt(edit, contract, content or "")
        error = ""
        for _ in range(attempts):
            retry = f"\n\nIl tentativo precedente non va: {error}\nRiprova." if error else ""
            try:
                code = code_block(await self.ask(rung, WRITER_SYSTEM, prompt + retry, PIECE_EFFORT))
            except ProviderError as exc:
                return str(exc)[:200]
            if code is None:
                error = "manca il blocco di codice"
                continue
            if edit.new:
                candidate, name = code + "\n", "create_file"
                arguments: dict[str, Any] = {
                    "path": edit.file, "content": candidate,
                    "new_folder": True,  # il percorso l'ha deciso l'architetto nel piano
                }  # fmt: skip
            else:
                assert content is not None
                if rung == self.roles.writer and copies_neighbours(edit, content, code):
                    error = "hai ricopiato le righe vicine invece di scrivere il PEZZO richiesto"
                    continue
                lines = content.replace("\r\n", "\n").split("\n")
                start, end = (edit.start - 1, edit.end - 1) if append else (edit.start, edit.end)
                first = lines[start - 1] if start <= len(lines) else ""
                if append:  # in fondo al file: l'ultima riga resta, il nuovo testo segue
                    code = f"{first}\n{code}"
                try:
                    candidate = replace_lines(content, first, code, start, end)
                except ProposalError as exc:
                    error = str(exc)
                    continue
                if candidate == content:
                    return None  # niente da cambiare
                name = "propose_edit"
                arguments = {"path": edit.file, "old_text": first, "new_text": code,
                             "start_line": start, "end_line": end}  # fmt: skip
            if broken := await self.syntax_error(edit.file, candidate):
                error = broken
                continue
            arguments["explanation"] = edit.instructions[:300]
            if (refused := await self.propose(rung.model, name, arguments)) is None:
                return None
            error = refused
        return error

    async def review(self, request: str) -> int:
        """L'architetto rilegge il diff accanto alle modifiche richieste: con il solo diff non può
        sapere che cosa manca, soprattutto nei file nuovi. Restituisce quante correzioni ha
        applicato. Senza riserve: un modello più debole «corregge» e rompe (visto dal vivo: tolta
        una graffa)."""
        reviewer = self.roles.architects[0]
        diffs = []
        for path in self.changed:
            target = Path(self.root) / path
            before = ""
            if target.is_file():
                before = target.read_text(encoding="utf-8", errors="replace")
            diffs.append(unified_diff(path, before, self.content(path) or ""))
        try:
            diff = "".join(diffs)
            prompt = f"{request}\n\nDiff:\n{diff[:DIFF_CHARS]}"
            answer = await self.ask(reviewer, REVIEW_SYSTEM, prompt, REVIEW_EFFORT)
            fixes = _json_in(answer).get("correzioni") or []
        except (ProviderError, ValueError, AttributeError) as exc:
            await self.note(f"Rilettura del diff non riuscita ({str(exc)[:120]}): resta com'è.")
            return 0
        applied = unresolved = 0
        for fix in fixes:
            if not isinstance(fix, dict):
                continue
            path = str(fix.get("file") or "")
            old, new = str(fix.get("cerca") or ""), str(fix.get("sostituisci") or "")
            try:
                content = self.content(path)
                if content is None:
                    unresolved += 1
                    continue
                broken = await self.syntax_error(path, replace_once(content, old, new))
            except (ProposalError, ValueError, OSError):
                unresolved += 1
                continue
            if broken:
                unresolved += 1
                await self.note(f"Correzione scartata: romperebbe la sintassi di {path}.")
                continue
            arguments = {"path": path, "old_text": old, "new_text": new,
                         "explanation": "correzione in rilettura"}  # fmt: skip
            if await self.propose(reviewer.model, "propose_edit", arguments) is None:
                applied += 1
            else:
                unresolved += 1
        self.reread = reviewer.remote and not unresolved and len(diff) <= DIFF_CHARS
        return applied


async def write(
    provider: ModelProvider,
    sessionmaker: async_sessionmaker[AsyncSession],
    prepared: PreparedChat,
    roles: Roles,
    task: str,
    forward: Forward,
    num_ctx: int | None = None,
) -> AgentResult | None:
    """Esegue il compito in modo ibrido. None: non si è proposto niente, si fa come sempre."""
    token = REPEATS_ALLOWED.set(True)
    try:
        return await _write(provider, sessionmaker, prepared, roles, task, forward, num_ctx)
    finally:
        REPEATS_ALLOWED.reset(token)


async def _write(
    provider: ModelProvider,
    sessionmaker: async_sessionmaker[AsyncSession],
    prepared: PreparedChat,
    roles: Roles,
    task: str,
    forward: Forward,
    num_ctx: int | None = None,
) -> AgentResult | None:
    if not {"propose_edit", "create_file"} <= offered_tools(prepared):
        return None  # senza gli strumenti di modifica ogni proposta sarebbe rifiutata
    began = time.monotonic()
    session = _Session(provider, sessionmaker, prepared, roles, num_ctx or DEFAULT_CTX, forward)
    architect, writer = roles.architects[0], roles.writer
    await session.note(f"Scrittura ibrida: {architect.label} pianifica, {writer.label} scrive.")

    async def search_terms(prompt: str) -> str:
        return await session.ask(writer, "Rispondi solo con il JSON richiesto.", prompt)

    try:
        code, snippets = await code_context.relevant_code(
            session.root, task, search_terms, overlay=prepared.overlay
        )
        if not code:
            return None
        await session.note(f"Codice pertinente trovato in {len(snippets)} file.")
        readme = await asyncio.to_thread(code_context.project_readme, session.root)
        rules = f"README del progetto (come deve comportarsi):\n{readme}\n\n" if readme else ""
        prompt = f"{task}\n\n{rules}{code}"
        contract, edits = parse_plan(await session.ask_architect(PLAN_SYSTEM, prompt, PLAN_EFFORT))
    except (ProviderError, ValueError, OSError) as exc:
        await session.note(f"Pianificazione non riuscita ({str(exc)[:160]}): procedo come sempre.")
        return None
    if not edits:
        return None
    await session.note(f"Piano: {len(edits)} modifiche.")

    by_writer = by_architect = 0
    failed: list[str] = []
    for edit in edits:
        try:
            error = await session.try_edit(writer, edit, contract, WRITER_ATTEMPTS)
            if error is None:
                by_writer += 1
                continue
            await session.note(
                f"{writer.label} non riesce su {edit.file} ({edit.where}): la scrive "
                f"{architect.label}."
            )
            error = await session.try_edit(architect, edit, contract, 1)
        except (ValueError, OSError) as exc:  # percorso fuori dal workspace, file illeggibile
            error = str(exc)
        if error is None:
            by_architect += 1
        else:
            failed.append(f"{edit.file} ({edit.where}): {error[:160]}")
    if not session.proposals:
        return None
    fixes = await session.review(requested(edits, contract))

    summary = (
        f"Modifiche proposte con la scrittura ibrida: {by_writer} scritte da {writer.label}, "
        f"{by_architect} da {architect.label}, {fixes} correzioni in revisione.\n\n"
        f"## Consegna\n- Fatto: {contract[:600] or 'vedi le modifiche proposte'}\n"
        f"- File: {', '.join(session.changed)}\n- Verifiche: nessuna\n"
        f"- Da fare: {'; '.join(failed) if failed else 'niente'}"
    )
    message_id = await _save_message(
        sessionmaker, _assistant_row(prepared, writer.model, summary, [], None)
    )
    await forward(ServerSentEvent(event="token", data={"text": summary}))
    stats = {
        "message_id": str(message_id),
        "request_id": prepared.request_id,
        "model": writer.model,
        "think": None,
        "remote": any(r.remote for r in roles.architects[:1]),
        "tokens_in": session.paid_in,
        "tokens_out": session.paid_out,
        "local_tokens_in": session.local_in,
        "local_tokens_out": session.local_out,
        "cost_usd": round(session.cost, 6) if session.cost else None,
        "duration_ms": int((time.monotonic() - began) * 1000),
        "steps": len(edits),
        "reread": session.reread and not failed,
    }
    await forward(ServerSentEvent(event="done", data=stats))
    return AgentResult(
        text=summary, model=writer.model, stats=stats, tools=session.tools,
        proposals=session.proposals,
    )  # fmt: skip
