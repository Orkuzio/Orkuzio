"""Verifica prima di chiudere un lavoro in chat: i test del progetto e i nomi non definiti.

Un agente da solo non ha chi lo rivede. Misurato: tre lavori sbagliati su dieci, tutti consegnati
senza provare il codice finale (una volta con «tutti i test passano» e cinque test falliti). I
test partono solo dove partirebbero da soli anche se li chiedesse il modello: nella sandbox, con
le stesse regole. L'esito è un comando come gli altri, che l'utente vede, non una frase del
modello. Il tavolo ha già la sua revisione."""

import ast
import asyncio
import builtins
import re
import symtable
from collections.abc import AsyncIterator
from pathlib import Path
from uuid import uuid4

from fastapi.sse import ServerSentEvent
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.llm.base import ChatMessage, ToolCall
from app.sandbox import runner, test_output
from app.sandbox.autocheck import TEST_TIMEOUT_S, _read, has_npm_test, standalone_tests
from app.security import policy
from app.services.chat.persistence import _assistant_row, _save_message
from app.services.chat.prepare import PreparedChat
from app.services.chat.prompts import TOOL_PREVIEW_CHARS
from app.services.chat.tools import WRITES, _execute_tool, offered_tools
from app.services.proposals import unified_diff
from app.tools import commands
from app.tools.base import ToolResult
from app.workspace import files

MAX_FIXES = 2  # correzioni chieste; poi si chiude dicendo che cosa non va
TESTS_REASON = "Verifica automatica prima di chiudere"
NOT_CODE = (".md", ".txt", ".rst", ".csv", ".svg")
PYTHON_TEST = re.compile(r"(?:^|/)(?:test_[^/]*|[^/]*_test)\.py$")
# Un comando di test lanciato dal modello vale se copre tutto, non un solo file o caso.
TEST_COMMAND = re.compile(r"\bpytest\b|\bnpm (?:run )?test\b")
PARTIAL = re.compile(r"\.py\b|::|\s-[km]\s+(?!pytest\b)|--(?:lf|ff|last-failed|collect-only|co)\b")
PYTEST_FAILED = re.compile(r"^(?:FAILED|ERROR) (\S+)", re.M)
PYTEST_NO_TESTS = 5
FIX = (
    "Verifica automatica: il lavoro non è finito.\n{problem}\n\nCorreggi adesso con propose_edit o "
    "create_file, poi rispondi di nuovo. Se è il codice a sbagliare correggi il codice; se è il "
    "valore atteso di un test (tuo, o che contraddice la richiesta o le regole scritte del "
    "progetto), correggi il test. Non togliere "
    "né indebolire i test per farli passare."
)
# Falliva già prima: solo chi ha letto la richiesta sa se andava sistemato. Visto dal vivo: «due
# test non passano, sistemali», uno corretto e l'altro scusato perché era già rosso.
ABOUT_TESTS = re.compile(r"\btests?\b|\bpytest\b|\bCI\b", re.I)
ASK_OLD = (
    "Verifica automatica: questi test fallivano già prima delle tue modifiche e falliscono "
    "ancora.\n{problem}\n\nSe la richiesta era di sistemarli, il lavoro non è finito: correggi "
    "adesso quello che è sbagliato, il codice o il test, seguendo la richiesta e la "
    "documentazione del progetto. Se non c'entrano con la richiesta non toccarli: rispondi di "
    "nuovo e di' quali restano rossi."
)
# Un test rosso che ora passa non prova che il codice sia giusto. Visto dal vivo: il README diceva
# una regola, il test il contrario, e il modello ha cambiato il codice giusto per farlo passare.
ASK_RULES = (
    "Verifica automatica: questi test fallivano prima delle tue modifiche e adesso passano: "
    "{names}.\nUn test può essere sbagliato: contano la richiesta e le regole scritte del "
    "progetto.\n\nRichiesta:\n{request}\n{docs}\nLe tue modifiche:\n```diff\n{diff}\n```\n\nPer "
    "ognuno di quei test controlla che cosa pretende e che cosa dicono le regole. Se il test "
    "contraddice una regola, rimetti il codice com'era e correggi il test con propose_edit. Se "
    "il test segue le regole, non cambiare niente. Poi scrivi di "
    "nuovo la risposta completa per l'utente, dicendo quali test erano sbagliati, se ce ne sono; "
    "non parlare di questa verifica."
)
DOCS_CHARS, DIFF_CHARS = 4_000, 6_000
READMES = ("README.md", "README.rst", "README.txt", "readme.md")
STILL_RED = "\n\n> **Questi test fallivano già prima e falliscono ancora:** {names}"
STILL_BROKEN = "\n\n> **Attenzione: la verifica automatica fallisce ancora.** {summary}"

# --- nomi non definiti -----------------------------------------------------------------------

_KNOWN = frozenset(dir(builtins)) | {
    "__file__", "__path__", "__builtins__", "__annotations__", "__qualname__", "__module__",
    "WindowsError", "_",
}  # fmt: skip
# Nomi che arrivano o si controllano mentre il programma gira: qui non si può dire niente.
_DYNAMIC = re.compile(r"\bimport\s+\*|\bNameError\b|\bglobals\(\)|\bexec\(")


def _undefined(source: str) -> set[str]:
    if _DYNAMIC.search(source):
        return set()
    top = symtable.symtable(source, "<file>", "exec")
    defined = {
        s.get_name() for s in top.get_symbols()
        if s.is_assigned() or s.is_imported() or s.is_namespace() or s.is_annotated()
    }  # fmt: skip
    used = {s.get_name() for s in top.get_symbols() if s.is_referenced()}
    todo = list(top.get_children())
    while todo:
        table = todo.pop()
        todo += table.get_children()
        for s in table.get_symbols():
            if s.is_declared_global() and (s.is_assigned() or s.is_imported()):
                defined.add(s.get_name())
            if s.is_referenced() and s.is_global():
                used.add(s.get_name())
    return used - defined - _KNOWN


def python_problems(path: str, source: str, original: str | None) -> list[str]:
    """Errori certi nel file proposto, solo se non c'erano già: sintassi e nomi non definiti."""
    old: set[str] = set()
    if original is not None:
        try:
            old = _undefined(original)
        except (SyntaxError, ValueError):
            return []  # già illeggibile per questa versione di Python
    try:
        names = _undefined(source) - old
        tree = ast.parse(source)
    except SyntaxError as exc:
        return [f"{path}:{exc.lineno or 1}: errore di sintassi ({exc.msg})"]
    except ValueError:
        return []
    lines: dict[str, int] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and node.id in names:
            lines[node.id] = min(node.lineno, lines.get(node.id, node.lineno))
    return [
        f"{path}:{line}: il nome `{name}` non è definito"
        for name, line in sorted(lines.items(), key=lambda item: item[1])
    ]


# --- test del progetto -----------------------------------------------------------------------


def _test_commands(root: str, overlay: dict[str, str]) -> list[str]:
    stack = runner.detect_stack(root)
    if stack is None:
        return []
    if stack.name == "python":
        found = any(PYTHON_TEST.search(f) for f in [*overlay, *files.list_files(root)])
        return ["python -m pytest -q"] if found else []
    if stack.name == "node":
        package = overlay.get("package.json")
        text = package if package is not None else _read(Path(root) / "package.json")
        return ["npm test"] if has_npm_test(text) else []
    return [f"php {path}" for path in standalone_tests(root, overlay) if " " not in path]


def _covers_everything(command: str) -> bool:
    return (
        bool(TEST_COMMAND.search(command))
        and not PARTIAL.search(command)
        and commands.exit_code_counts(command)
    )


def _blame(after: str, before_code: int | None, before: str) -> bool:
    """I fallimenti vengono da questo lavoro? No se c'erano già tutti senza le modifiche."""
    if before_code in (0, PYTEST_NO_TESTS):
        return True
    failed = set(PYTEST_FAILED.findall(after))
    return bool(failed - set(PYTEST_FAILED.findall(before)))


def _concerns(request: str, after: str, before: str) -> bool:
    """I test già rossi fanno parte del lavoro? Sì se la richiesta parla di test, o se le
    modifiche ne hanno già fatto passare qualcuno."""
    fixed = set(PYTEST_FAILED.findall(before)) - set(PYTEST_FAILED.findall(after))
    return bool(ABOUT_TESTS.search(request) or fixed)


class FinalCheck:
    """Tiene il conto delle modifiche del turno e, prima della risposta finale, le prova."""

    def __init__(
        self, sessionmaker: async_sessionmaker[AsyncSession], prepared: PreparedChat
    ) -> None:
        self.sessionmaker, self.prepared = sessionmaker, prepared
        self.edited: set[str] = set()
        self.tested = False  # il modello ha già lanciato tutti i test dopo l'ultima modifica
        self.sandboxed = False  # e li ha lanciati nella sandbox, cioè sulle modifiche proposte
        self.fixes = 0
        self.asked_old = False  # chiesto una volta dei test già rossi prima
        self.old = ""  # test già rossi, da far guardare al modello
        self.red = ""  # quelli che restano rossi, per l'utente
        self.was_red: set[str] = set()  # test visti fallire prima di toccare qualcosa
        self.asked_rules = False  # chiesto una volta se quei test seguono le regole
        self.passed = False  # tutti i test passano, con le modifiche di adesso
        self.problem = ""  # per il modello
        self.summary = ""  # per l'utente
        self.ran: list[tuple[ToolCall, ToolResult]] = []
        self.fix: list[ChatMessage] = []  # messaggi con cui il modello riprende il lavoro
        self.content = ""  # la risposta da salvare

    def on_result(self, call: ToolCall, result: ToolResult) -> None:
        if result.is_error or result.display.get("repeated"):
            return
        if call.name in WRITES:
            self.edited.add(str(result.display.get("path") or call.arguments.get("path") or ""))
            self.tested = False
        elif call.name == "run_command" and result.display.get("exit_code") == 0:
            command = str(call.arguments.get("command") or "")
            if _covers_everything(command):
                self.tested = True
                self.sandboxed = bool(result.display.get("sandbox"))
        elif call.name == "run_command" and not self.edited:
            self.was_red.update(PYTEST_FAILED.findall(result.content))

    def _bent(self) -> list[str]:
        """I test che fallivano e che questo lavoro non ha toccato: il codice è stato adattato a
        loro. Chi ha già corretto il test ha già scelto: chiederglielo di nuovo gli faceva disfare
        il lavoro giusto (visto dal vivo)."""
        return sorted(t for t in self.was_red if t.split("::")[0] not in self.edited)

    def pending(self) -> list[str]:
        """I file di questo turno con modifiche ancora proposte (non quelle ritirate)."""
        overlay, root = self.prepared.overlay or {}, Path(self.prepared.workspace_root or "")
        return sorted(p for p in self.edited if p in overlay and overlay[p] != _read(root / p))

    @property
    def proved(self) -> bool:
        """Tutti i test passano sul lavoro finito: provate le modifiche, non i file di prima."""
        return self.passed and (bool(self.ran) or self.sandboxed)

    def warning(self) -> str:
        """Che cosa non va ancora, per l'utente."""
        text = STILL_BROKEN.format(summary=self.summary) if self.problem else ""
        return text + (STILL_RED.format(names=self.red) if self.red else "")

    async def verdict(self, model: str) -> AsyncIterator[ServerSentEvent]:
        """Prova il lavoro senza chiedere altro al modello: l'esito è in `passed` e `warning`."""
        async for event in self._run(model):
            yield event

    def changed(self) -> dict[str, str]:
        overlay = self.prepared.overlay or {}
        return {p: overlay[p] for p in self.edited if p in overlay and not p.endswith(NOT_CODE)}

    async def _may_run(self) -> bool:
        """Solo se il comando partirebbe senza chiedere niente a nessuno, nella sandbox."""
        prepared = self.prepared
        decision = policy.decide("run_command", offered_tools(prepared), prepared.conversation_id)
        if not decision.allowed or decision.force_approval:
            return False
        async with self.sessionmaker() as session:
            settings = await commands.load_command_settings(session)
        return (
            settings.sandbox
            and settings.sandbox_all
            and await asyncio.to_thread(commands.sandbox_ready)
        )

    def _static(self, root: Path, changed: dict[str, str]) -> list[str]:
        found: list[str] = []
        for path, source in sorted(changed.items()):
            if path.endswith(".py"):
                target = root / path
                original = target.read_text("utf-8", "replace") if target.is_file() else None
                found += python_problems(path, source, original)
        return found

    async def close(self, model: str, content: str) -> AsyncIterator[ServerSentEvent]:
        """Prova il lavoro prima di consegnare `content`. Dopo: `fix` se il modello deve
        riprendere, altrimenti `content` è la risposta (con un avviso se qualcosa non va)."""
        self.fix, self.content = [], content
        async for event in self._run(model):
            if event.event == "tool_call" and not self.ran:
                # I comandi stanno prima della risposta, come nella chat salvata.
                yield ServerSentEvent(event="retract", data={})
            yield event
        ask_rules = bool(self._bent()) and self.passed and not self.asked_rules
        if ask_rules:
            self.asked_rules = True
            self.fix = self._resume(content, await asyncio.to_thread(self._rules))
            if not self.ran:
                yield ServerSentEvent(event="retract", data={})
            yield ServerSentEvent(event="notice", data={
                "text": "I test che fallivano ora passano: chiedo di controllare che seguano le "
                        "regole del progetto.",
            })  # fmt: skip
            return
        ask_old = bool(self.old) and not self.problem and not self.asked_old
        if (self.problem or ask_old) and self.fixes < MAX_FIXES:
            self.fixes += 1
            self.asked_old = self.asked_old or ask_old
            self.fix = self._resume(
                content,
                FIX.format(problem=self.problem) if self.problem
                else ASK_OLD.format(problem=self.old),
            )  # fmt: skip
            if not self.ran:
                yield ServerSentEvent(event="retract", data={})
            yield ServerSentEvent(event="notice", data={
                "text": "Verifica prima di chiudere: qualcosa non va, chiedo di correggere. "
                        f"{self.summary}",
            })  # fmt: skip
            return
        warning = self.warning()
        self.content = content + warning
        if text := (self.content if self.ran else warning):
            yield ServerSentEvent(event="token", data={"text": text})

    async def _run(self, model: str) -> AsyncIterator[ServerSentEvent]:
        """Gli eventi della verifica; l'esito resta in `problem` (vuoto se va tutto bene)."""
        prepared = self.prepared
        self.problem, self.summary, self.ran = "", "", []
        self.old = self.red = ""
        self.passed = False
        changed, root = self.changed(), prepared.workspace_root
        if prepared.actor != "chat" or not prepared.workspace_id or not root or not changed:
            return
        static = await asyncio.to_thread(self._static, Path(root), changed)
        problems = list(static)
        summary = [f"Errore nel codice: {static[0]}."] if static else []
        if not self.tested and await self._may_run():
            overlay = prepared.overlay or {}
            for command in await asyncio.to_thread(_test_commands, root, overlay):
                call = ToolCall(
                    id=f"check-{uuid4().hex[:12]}", name="run_command",
                    arguments={"command": command, "reason": TESTS_REASON},
                )  # fmt: skip
                # Non sono comandi del modello: non contano per i suoi limiti sulle ripetizioni.
                prepared.commands_run.clear()
                prepared.seen_reads.clear()
                await _save_message(
                    self.sessionmaker, _assistant_row(prepared, model, "", [call], None)
                )
                yield ServerSentEvent(event="tool_call", data={
                    "id": call.id, "name": call.name, "arguments": call.arguments,
                })  # fmt: skip
                result, _ = await _execute_tool(self.sessionmaker, prepared, call)
                self.ran.append((call, result))
                yield ServerSentEvent(event="tool_result", data={
                    "id": call.id, "name": call.name, "ok": not result.is_error,
                    "display": result.display, "preview": result.for_model()[:TOOL_PREVIEW_CHARS],
                })  # fmt: skip
                code = result.display.get("exit_code")
                if not isinstance(code, int) or code in (0, PYTEST_NO_TESTS):
                    continue  # non eseguito o scaduto: non prova niente
                before = await runner.run(
                    str(prepared.workspace_id), root, commands.parse_command(command),
                    limit_s=TEST_TIMEOUT_S,
                )  # fmt: skip
                if not _blame(result.content, before.exit_code, before.output):
                    yield ServerSentEvent(event="notice", data={
                        "text": f"«{command}» falliva già prima di queste modifiche."
                    })  # fmt: skip
                    if _concerns(prepared.request, result.content, before.output):
                        names = PYTEST_FAILED.findall(result.content)
                        self.red = ", ".join(f"`{n}`" for n in names[:5]) or f"`{command}`"
                        self.old = (f"$ {command} → uscita {code}\n"
                                    f"{test_output.failures(result.content)}")  # fmt: skip
                    continue
                problems.append(f"$ {command} → uscita {code}\n"
                                f"{test_output.failures(result.content)}")  # fmt: skip
                summary.append(f"«{command}» termina con errori.")
        self.problem, self.summary = "\n".join(problems), " ".join(summary)
        self.passed = not static and (
            all(r.display.get("exit_code") == 0 for _, r in self.ran) if self.ran else self.tested
        )

    def _rules(self) -> str:
        """La domanda sui test tornati verdi, con le regole scritte e le modifiche."""
        root, overlay = Path(self.prepared.workspace_root or ""), self.prepared.overlay or {}
        docs = ""
        for name in READMES:
            text = overlay.get(name) or _read(root / name)
            if text:
                docs = f"\n{name}:\n{text[:DOCS_CHARS]}\n"
                break
        diff = "".join(
            unified_diff(path, _read(root / path) or "", source)
            for path, source in sorted(self.changed().items())
        )
        return ASK_RULES.format(
            names=", ".join(f"`{n}`" for n in self._bent()[:10]),
            request=self.prepared.request[:2_000], docs=docs, diff=diff[:DIFF_CHARS],
        )  # fmt: skip

    def _resume(self, content: str, ask: str) -> list[ChatMessage]:
        """La risposta, i comandi della verifica e la domanda con cui il modello riprende."""
        return [
            ChatMessage(role="assistant", content=content,
                        tool_calls=tuple(call for call, _ in self.ran)),
            *(ChatMessage(role="tool", content=result.for_model(), tool_name=call.name,
                          tool_call_id=call.id) for call, result in self.ran),
            ChatMessage(role="user", content=ask),
        ]  # fmt: skip
