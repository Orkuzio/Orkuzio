"""Il giudice sull'obiettivo: a lavoro finito, un secondo sguardo su richiesta e codice.

I test che passano non dicono se la richiesta è soddisfatta: in 47 lavori sbagliati misurati i test
del progetto erano tutti verdi. Il giudice non ha scritto il lavoro e non vede come ci si è
arrivati: ha solo la richiesta, le regole scritte del progetto e i file come sono adesso.

Una regola alla volta, eseguendo il codice a mano: chiesto tutto insieme lo stesso modello approva
quasi sempre. Una violazione conta solo se la conferma una seconda lettura: la prima sbaglia
spesso i conti. Misure in docs/DOCUMENTATION.md."""

import asyncio
import posixpath
import re
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Collection, Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path, PurePosixPath

from fastapi.sse import ServerSentEvent

from app.agents.auto import Rung
from app.llm.base import ChatMessage, ModelProvider, ProviderError, TextDelta, Usage
from app.orchestration.code_context import README, project_readme
from app.runtime.runaway import CHECK_EVERY_CHARS, repeating
from app.services.chat.prepare import PreparedChat
from app.services.team.names import buried_functions
from app.services.team.prompts import missing_names
from app.workspace.sandbox import resolve_in_workspace, strip_root_name

FILES_CHARS, AROUND_CHARS = 24_000, 12_000
MAX_REQUEST_RULES, MAX_README_RULES = 12, 16
RULE_MIN_CHARS, RULE_MAX_CHARS = 25, 400
MAX_ROUNDS = 2  # volte in cui il lavoro torna indietro; poi si consegna dicendo il dubbio
MAX_FOUND = 3  # difetti confermati: bastano per far riprendere il lavoro

SYSTEM = (
    "Controlli un lavoro sul codice, una regola alla volta. Il codice può essere sbagliato: non "
    "fidarti dei nomi e dei commenti.\n"
    "Per la REGOLA indicata trova le righe del codice che la mettono in pratica ed eseguile a "
    "mano, riga per riga, con un esempio piccolo in cui la regola si veda bene. Scrivi il "
    "risultato del codice e quello che vuole la regola. Massimo 8 righe.\n"
    "L'ultima riga è una sola di queste:\n"
    "ESITO: RISPETTATA\n"
    "ESITO: VIOLATA - <esempio: ingresso, risultato del codice, risultato voluto>\n"
    "ESITO: NON RIGUARDA (la regola parla d'altro o nei file mostrati non c'è il codice che serve "
    "per dirlo)"
)
OF_REQUEST = (
    "FRASE DELLA RICHIESTA DA CONTROLLARE:\n{rule}\nSe descrive un problema o un errore, la "
    "regola è che ADESSO, con il codice mostrato, non succeda più: se è sparito è RISPETTATA."
)
OF_README = "REGOLA DEL README DA CONTROLLARE:\n{rule}"
AGAIN = (
    "\n\nUn altro revisore sostiene che è violata: «{why}». Può sbagliarsi. Rifai tu il conto da "
    "capo sul codice e decidi."
)
# Un modello a pagamento, o con poche richieste al minuto, legge tutte le regole in una volta.
TOGETHER = (
    "\n\nLe regole sono più di una e sono numerate: per ognuna scrivi il conto e poi una riga "
    "sua con il numero davanti, per esempio «3. ESITO: RISPETTATA»."
)
NUMBERED = re.compile(r"^\W*(\d+)\W*ESITO\W{0,6}(RISPETTATA|VIOLATA|NON)\b(.*)", re.I | re.M)
OUTCOME = re.compile(r"ESITO\W{0,6}(RISPETTATA|VIOLATA|NON)\b(.*)", re.I)
RESUME = (
    "Controllo sull'obiettivo: un revisore ha confrontato il tuo lavoro con la richiesta e con le "
    "regole scritte del progetto, e segnala:\n{problems}\n\nPuò sbagliarsi: rifai il conto sul "
    "codice. Se ha ragione correggi adesso con propose_edit o create_file. Se ha torto non "
    "cambiare niente. Poi scrivi di nuovo la risposta completa per l'utente, senza parlare di "
    "questo controllo."
)
CHECKING = "Controllo che il lavoro rispetti la richiesta…"
RESUMING = "Il controllo sull'obiettivo segnala qualcosa: chiedo di verificare e correggere."
DOUBT = "\n\n> **Da controllare: il lavoro potrebbe non rispettare tutta la richiesta.** {problems}"
# «`rate.py`: pagamento a rate.» è l'elenco dei file, non una regola.
# Un file indicato nella richiesta con la sua cartella («bollette/calcolo.py»), non un indirizzo.
NAMED_FILE = re.compile(r"(?<![\w./:-])(?:\./)?((?:[\w-]+/)+[\w.-]*\w\.[A-Za-z]\w{0,7})(?![\w/])")
PY_IMPORT = re.compile(r"^\s*(?:from|import)\s+(\.*)([A-Za-z_][\w.]*)", re.M)
JS_IMPORT = re.compile(r"""(?:from|require\(|import)\s*['"](\.[^'"]+)['"]""")
FILE_ENTRY = re.compile(r"`[\w./-]+`\s*:")

Ask = Callable[[list[ChatMessage]], Awaitable[str]]


@dataclass(frozen=True)
class Problem:
    rule: str
    why: str


@dataclass(frozen=True)
class Verdict:
    """`complete` è falso se il controllo non è arrivato in fondo: allora non è un sì."""

    problems: tuple[Problem, ...] = ()
    complete: bool = True

    @property
    def ok(self) -> bool:
        return self.complete and not self.problems

    def listed(self) -> str:
        return "\n".join(f"- «{p.rule}»: {p.why}" for p in self.problems)


@dataclass(frozen=True)
class Evidence:
    request: str
    readme: str
    changed: Mapping[str, str] = field(default_factory=dict)  # percorso → com'è adesso
    around: Mapping[str, str] = field(default_factory=dict)  # i file che quelli importano


def sentences(text: str) -> list[str]:
    """Le frasi di un testo, senza titoli, codice e frammenti."""
    text = re.sub(r"```.*?(?:```|\Z)", "\n\n", text, flags=re.S)
    out: list[str] = []
    for block in re.split(r"\n\s*\n|\n(?=\s*(?:[-*+#]|\d+[.)])\s)", text):
        if block.lstrip().startswith("#"):
            block = block.lstrip().partition("\n")[2]
        line = re.sub(r"^\s*(?:[-*+]|\d+[.)])\s+", "", " ".join(block.split()))
        out += [
            s.strip()[:RULE_MAX_CHARS]
            for s in re.split(r"(?<=[.;!?])\s+(?=[A-ZÀ-Ý`«\d])", line)
            if len(s.strip()) >= RULE_MIN_CHARS
        ]
    return list(dict.fromkeys(out))


def rules(evidence: Evidence) -> list[str]:
    """Le domande da fare: ogni frase della richiesta, poi le regole del README."""
    whole = " ".join(evidence.request.split())[:RULE_MAX_CHARS]  # troppo corta per dividerla
    asked = sentences(evidence.request)[:MAX_REQUEST_RULES] or [whole] * bool(whole)
    written = [s for s in sentences(evidence.readme) if not FILE_ENTRY.match(s)]
    if len(written) > MAX_README_RULES:
        # Un README lungo: prima le regole che hanno più parole in comune con il lavoro.
        words = _stems(evidence.request + " " + " ".join(evidence.changed.values()))
        ranked = sorted(range(len(written)), key=lambda i: -len(_stems(written[i]) & words))
        written = [written[i] for i in sorted(ranked[:MAX_README_RULES])]
    return [OF_REQUEST.format(rule=r) for r in asked] + [OF_README.format(rule=r) for r in written]


def _stems(text: str) -> set[str]:
    return {w[:5] for w in re.findall(r"[^\W\d_]{4,}", text.lower())}


def imported_files(root: str | None, changed: Mapping[str, str]) -> dict[str, str]:
    """I file del progetto importati da quelli cambiati (Python, JavaScript e TypeScript): senza,
    il giudice non sa come si comporta ciò che il codice nuovo chiama."""
    found: dict[str, str] = {}
    for path, text in sorted(changed.items()):
        here = PurePosixPath(path).parent
        wanted: list[str] = []
        if path.endswith(".py"):
            for dots, module in PY_IMPORT.findall(text):
                base = here if dots else PurePosixPath()
                for _ in dots[1:]:
                    base = base.parent
                wanted.append(f"{base.joinpath(*module.split('.'))}.py")
        elif path.endswith((".ts", ".tsx", ".js", ".jsx", ".vue")):
            for module in JS_IMPORT.findall(text):
                target = posixpath.normpath(f"{here}/{module}")
                wanted += [target, *(target + end for end in (".ts", ".tsx", ".js", ".jsx"))]
        for rel in wanted:
            if rel in changed or rel in found or not root:
                continue
            try:
                target = resolve_in_workspace(root, rel)
                if target.is_file():
                    found[rel] = target.read_text("utf-8")
            except (OSError, ValueError):
                continue
    return found


def _files(changed: Mapping[str, str], limit: int = FILES_CHARS) -> tuple[str, bool]:
    """(i file cambiati, se ci stanno tutti): interi, perché su un diff non si segue il codice."""
    out, left = [], limit
    for path, text in sorted(changed.items(), key=lambda item: len(item[1])):
        if len(text) <= left:
            left -= len(text)
            out.append(f"### {path}\n```\n{text}\n```")
    return "\n".join(out), len(out) == len(changed)


def outcome(text: str) -> tuple[str, str]:
    """(RISPETTATA | VIOLATA | NON | vuoto, perché)."""
    found = OUTCOME.findall(text)
    if not found:
        return "", ""
    return found[-1][0].upper(), _reason(found[-1][1])


def _reason(text: str) -> str:
    return text.strip(" -*—–:.")[:500]


async def judge(
    evidence: Evidence, ask: Ask, deadline: float | None = None, together: bool = False
) -> Verdict:
    """Controlla una regola per volta con `ask`; `deadline` è un istante di time.monotonic().
    `together`: prima lettura in una richiesta sola, poi si rilegge soltanto ciò che non va."""
    code, whole = _files(evidence.changed)
    questions = rules(evidence)
    if not code or not questions:
        return Verdict(complete=False)
    # La parte comune sta davanti e non cambia: Ollama la legge una volta sola.
    base = (
        f"RICHIESTA:\n{evidence.request}\n\nREADME:\n{evidence.readme}\n\n"
        f"FILE CAMBIATI, COME SONO ADESSO:\n{code}\n\n"
    )
    if around := _files(evidence.around, AROUND_CHARS)[0]:
        base += f"FILE CHE IMPORTANO, NON CAMBIATI:\n{around}\n\n"

    async def send(question: str, system: str = SYSTEM) -> str:
        return await ask([ChatMessage("system", system), ChatMessage("user", base + question)])

    problems: list[Problem] = []
    first: dict[int, tuple[str, str]] = {}
    answered = useful = 0
    try:
        if together:
            numbered = "\n\n".join(f"{i}. {q}" for i, q in enumerate(questions, 1))
            for n, result, why in NUMBERED.findall(await send(numbered, SYSTEM + TOGETHER)):
                first[int(n) - 1] = (result.upper(), _reason(why))
        for i, question in enumerate(questions):
            if deadline is not None and time.monotonic() > deadline:
                return Verdict(tuple(problems), complete=False)
            result, why = first.get(i, ("", "")) if together else outcome(await send(question))
            answered += bool(result)
            useful += result == "RISPETTATA"
            if result != "VIOLATA":
                continue
            again = question + AGAIN.format(why=why or "non dice perché")
            result, second = outcome(await send(again))
            if result == "VIOLATA":
                rule = question.split("\n")[1]
                problems.append(Problem(rule, second or why or "non è rispettata"))
                if len(problems) >= MAX_FOUND:
                    break
    except ProviderError:
        return Verdict(tuple(problems), complete=False)
    # Risposte senza esito (il modello non sa fare il giudice), o nessuna regola che riguardi il
    # codice: non ha visto difetti, ma non ha nemmeno controllato. Non è un sì.
    seen = bool(useful) and answered * 2 >= len(questions)
    return Verdict(tuple(problems), complete=whole and seen)


def reader(provider: ModelProvider, rung: Rung, num_ctx: int | None, spent: list[Usage]) -> Ask:
    """Chi legge è il modello che ha fatto il lavoro, senza la conversazione: stessa privacy, e
    nessun altro modello da caricare. In `spent` che cosa è costato."""

    async def ask(messages: list[ChatMessage]) -> str:
        parts: list[str] = []
        size = checked = 0
        async for event in provider.chat_stream(
            rung.model, messages, think=False if "thinking" in rung.capabilities else None,
            num_ctx=num_ctx,
        ):  # fmt: skip
            if isinstance(event, TextDelta):
                parts.append(event.text)
                size += len(event.text)
                if size - checked >= CHECK_EVERY_CHARS:
                    checked = size
                    if repeating("".join(parts)):
                        return ""  # gira a vuoto: per questa regola non c'è risposta
            elif isinstance(event, Usage):
                spent.append(event)
        return "".join(parts)

    return ask


def missing_file(request: str, root: str, edited: Collection[str]) -> str:
    """Un file nominato nella richiesta che non c'è nemmeno dopo le modifiche. Visto dal vivo:
    chiesto `calcolo.py`, creato `calculo.py`, e i test del progetto passavano."""
    for path in NAMED_FILE.findall(request):
        try:
            if strip_root_name(Path(root).resolve(), path) not in edited:
                resolve_in_workspace(root, path)
        except (OSError, ValueError):
            return path
    return ""


def facts(request: str, root: str | None, changed: dict[str, str]) -> tuple[Problem, ...]:
    """Quello che si vede senza chiedere a nessuno: file, nomi e funzioni chiesti che non ci sono.
    Misurato su lavori finiti e provati: 8 dei 47 sbagliati, nessuno dei 140 giusti."""
    found: list[Problem] = []
    if root and (path := missing_file(request, root, changed)):
        found.append(Problem(path, "la richiesta lo nomina, ma questo file non c'è"))
    for text in buried_functions(request, root, changed):
        found.append(Problem(text, "chiesta come funzione: così non si può importare"))
    if names := missing_names(request, changed):
        found.append(
            Problem(", ".join(names[:6]), "la richiesta lo nomina, ma nei file cambiati non c'è")
        )
    return tuple(found)


def step_price(rung: Rung, usage: Usage | None) -> float | None:
    if usage is None:
        return None
    if usage.cost_usd is not None:
        return usage.cost_usd
    return rung.cost(usage.tokens_in, usage.tokens_out)


class GoalCheck:
    """Il giudice dentro una risposta della chat: quando parte, quante volte, che cosa ne resta."""

    def __init__(self, prepared: PreparedChat) -> None:
        self.prepared = prepared
        self.rounds = 0
        self.verdict: Verdict | None = None
        self.seen: dict[str, str] | None = None  # il lavoro com'era all'ultimo controllo
        self.fix: list[ChatMessage] = []  # messaggi con cui il modello riprende il lavoro
        self.spent: list[Usage] = []
        self.rung: Rung | None = None

    def due(self, changed: Mapping[str, str]) -> bool:
        """C'è del codice nuovo da guardare. Se dopo una segnalazione il modello non ha cambiato
        niente, i due non sono d'accordo: rifare il controllo non li mette d'accordo."""
        wanted = self.prepared.judge and self.prepared.actor == "chat"
        return wanted and bool(changed) and dict(changed) != self.seen

    async def review(
        self, changed: dict[str, str], provider: ModelProvider, rung: Rung, content: str,
        num_ctx: int | None, deadline: float | None,
    ) -> AsyncIterator[ServerSentEvent]:  # fmt: skip
        """Controlla il lavoro. Dopo: `fix` se il modello deve riprendere, altrimenti il dubbio
        che resta è in `warning`."""
        if self.due(changed):
            yield ServerSentEvent(event="notice", data={"text": CHECKING})
            self.seen, self.rung = changed, rung
            request, root = self._request(), self.prepared.workspace_root
            if certain := await asyncio.to_thread(facts, request, root, changed):
                self.verdict = Verdict(certain)  # prima questi: poi il codice sarà un altro
            else:
                evidence = Evidence(
                    request, self._readme(), changed,
                    await asyncio.to_thread(imported_files, root, changed),
                )  # fmt: skip
                ask = reader(provider, rung, num_ctx, self.spent)
                self.verdict = await judge(evidence, ask, deadline, together=rung.remote)
            if self.verdict.problems and self.rounds < MAX_ROUNDS:
                self.rounds += 1
                listed = self.verdict.listed()
                self.fix = [
                    ChatMessage(role="assistant", content=content),
                    ChatMessage(role="user", content=RESUME.format(problems=listed)),
                ]
                yield ServerSentEvent(event="retract", data={})
                yield ServerSentEvent(event="notice", data={"text": RESUMING, "detail": listed})
                return
        if doubt := self.warning():
            yield ServerSentEvent(event="token", data={"text": doubt})

    def bill(
        self, usage: Usage | None, totals: dict[str, int]
    ) -> tuple[Usage | None, int, float | None]:
        """(consumo da salvare con la risposta, token a pagamento, costo) del controllo."""
        for item in self.spent:
            for key in totals:
                totals[key] += getattr(item, key, None) or 0
        if self.rung is None or not self.spent:
            return usage, 0, None
        prices = [p for u in self.spent if (p := step_price(self.rung, u)) is not None]
        cost = sum(prices) if prices else None
        if not self.rung.remote or usage is None:
            return usage, 0, cost
        tokens_in = sum(u.tokens_in or 0 for u in self.spent)
        tokens_out = sum(u.tokens_out or 0 for u in self.spent)
        billed = replace(
            usage,
            tokens_in=(usage.tokens_in or 0) + tokens_in,
            tokens_out=(usage.tokens_out or 0) + tokens_out,
        )
        return billed, tokens_in + tokens_out, cost

    def _request(self) -> str:
        """«Sì, procedi» non dice che cosa fare: conta anche la richiesta di prima."""
        request = self.prepared.request
        if sentences(request):
            return request
        for message in reversed(self.prepared.history):
            if message.role == "user" and sentences(message.content):
                return f"{message.content}\n\n{request}"
        return request

    def _readme(self) -> str:
        """Quello proposto in questo lavoro, se c'è, altrimenti quello su disco."""
        for path, text in (self.prepared.overlay or {}).items():
            if README.match(path):
                return text
        root = self.prepared.workspace_root
        return project_readme(Path(root)) if root else ""

    def warning(self) -> str:
        """Il dubbio che resta, per l'utente."""
        if self.verdict is None or not self.verdict.problems:
            return ""
        return DOUBT.format(
            problems=" ".join(f"«{p.rule}»: {p.why}." for p in self.verdict.problems)
        )
