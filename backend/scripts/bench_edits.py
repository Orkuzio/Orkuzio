# ruff: noqa: E501 — tabella dei compiti e del rapporto più leggibile su righe lunghe
"""Benchmark delle modifiche: ogni modello locale fa davvero dei compiti di correzione.

Diverso da bench_tools (solo la prima risposta): qui il modello lavora fino a 12 passi con gli
strumenti veri (lettura, ricerca, propose_edit, create_file) e le istruzioni del tavolo, su una
copia di examples/edit-bench. Alla fine le proposte si applicano e un controllo dice se il
compito è riuscito; per i file PHP anche `php -l` nella sandbox, se Docker c'è.

Misure per modello: compiti riusciti, modifiche tentate e fallite, compiti «raccontati» (dice di
aver modificato ma non ha proposto niente), passi, tempo, token. Servono a ordinare la scala Auto.

Uso (dalla cartella backend; usa la GPU, nessun modello cloud):
    .venv/bin/python -m scripts.bench_edits                         # modelli di default
    .venv/bin/python -m scripts.bench_edits qwen3:8b qwen2.5-coder:14b
    .venv/bin/python -m scripts.bench_edits --quick qwen3:8b        # 2 compiti, per provare
Il risultato va in docs/BENCHMARK_EDITS.md.
"""

import asyncio
import re
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.agents.text_tool_calls import extract_text_tool_calls
from app.config import get_settings
from app.db.models import Base, Workspace
from app.llm.base import (
    ChatMessage,
    ProviderError,
    TextDelta,
    ThinkingDelta,
    ToolCall,
    ToolCallDelta,
    Usage,
)
from app.llm.ollama import OllamaProvider
from app.orchestration.handoff import HANDOFF_RULE
from app.runtime.runaway import CHECK_EVERY_CHARS, repeating
from app.services.chat import TOOL_NAMES, system_prompt
from app.services.team.prompts import ACT_RULE, EDIT_RULE
from app.tools.base import ToolContext
from app.tools.workspace_tools import WORKSPACE_TOOLS, run_tool
from app.workspace import files

REPO = Path(__file__).resolve().parents[2]
FIXTURE = REPO / "examples" / "edit-bench"
OUTPUT = REPO / "docs" / "BENCHMARK_EDITS.md"
MAX_STEPS = 12
TOOLS = ("project_summary", "list_dir", "search", "read_file", "propose_edit", "create_file")
EDIT_TOOLS = ("propose_edit", "create_file")

DEFAULT_MODELS = [
    "qwen3:8b",
    "qwen3:8b+think",
    "qwen2.5-coder:7b",
    "qwen2.5-coder:14b",
    "llama3.1:8b",
    "mistral-small:24b",
]

Check = Callable[[dict[str, str]], bool]


def has(path: str, *needles: str) -> Check:
    return lambda f: all(n in f.get(path, "") for n in needles)


def lacks(path: str, *needles: str) -> Check:
    return lambda f: path in f and not any(n in f[path] for n in needles)


def both(*checks: Check) -> Check:
    return lambda f: all(c(f) for c in checks)


def matches(path: str, pattern: str) -> Check:
    return lambda f: re.search(pattern, f.get(path, ""), re.S) is not None


def python_average_ok(f: dict[str, str]) -> bool:
    scope: dict = {}
    try:
        exec(f.get("lib/stats.py", ""), scope)  # noqa: S102 — file del benchmark, copia locale
        return scope["average"]([]) == 0 and scope["average"]([2, 4]) == 3
    except Exception:  # noqa: BLE001
        return False


def js_sum_ok(f: dict[str, str]) -> bool:
    node = shutil.which("node")
    if not node:
        return "i <= a" in f.get("js/cart.js", "")
    with tempfile.TemporaryDirectory() as tmp:
        Path(tmp, "cart.js").write_text(f.get("js/cart.js", ""))
        out = subprocess.run(
            [node, "-e", "const c=require('./cart.js'); process.stdout.write(String(c.sumDays(5)))"],
            cwd=tmp, capture_output=True, text=True, timeout=20,
        )  # fmt: skip
        return out.stdout.strip() == "46"  # 10+10+10+8+8


@dataclass(frozen=True)
class Task:
    name: str
    prompt: str
    check: Check


TASKS = [
    Task("somma", "In action.php il metodo total() deve restituire la somma di $a e $b, non la "
         "differenza. Correggilo.", both(has("action.php", "$a + $b"), lacks("action.php", "$a - $b"))),
    Task("escape", "In action.php, show_name() stampa il nome del cliente senza escape: usa "
         "esc_html() sul valore stampato.", matches("action.php", r"echo\s+esc_html\(\s*\$name\s*\)")),
    Task("log", "In action.php togli i due error_log del metodo save(), che scrivono dati "
         "personali nei log. Il resto del metodo resta uguale.",
         both(lacks("action.php", "error_log"), has("action.php", "$_SESSION['booking'] = $data;"))),
    Task("nonce", "Nel form di views/form.php aggiungi il campo nonce di WordPress con "
         "wp_nonce_field( 'booking', 'booking_nonce' ), dentro i tag PHP, subito dopo l'input "
         "nascosto booking_data.",
         both(matches("views/form.php", r"<\?php\s+wp_nonce_field\(\s*'booking',\s*'booking_nonce'\s*\)"),
              has("views/form.php", 'name="booking_data"'))),
    Task("ciclo", "In js/cart.js sumDays(a) deve sommare i giorni da 1 ad a compresi, ma salta "
         "l'ultimo giorno. Correggi il ciclo.", js_sum_ok),
    Task("media", "In lib/stats.py average() va in errore con una lista vuota: in quel caso deve "
         "restituire 0.", python_average_ok),
    Task("rinomina", "In action.php rinomina il metodo calc_tot in calculate_total, aggiornando "
         "anche tutti i punti che lo chiamano.",
         both(lacks("action.php", "calc_tot"),
              lambda f: f.get("action.php", "").count("calculate_total") == 3)),
    Task("nuovo file", "Crea il file includes/helpers.php con una funzione PHP "
         "ip_format_price( $value ) che restituisce number_format( $value, 2, ',', '.' ).",
         matches("includes/helpers.php", r"function\s+ip_format_price\s*\(\s*\$value\s*\).*"
                 r"number_format\(\s*\$value\s*,\s*2\s*,\s*','\s*,\s*'\.'\s*\)")),
]  # fmt: skip


@dataclass
class Outcome:
    task: Task
    passed: bool
    steps: int
    edit_calls: int
    edit_errors: int
    told: bool  # dice di aver modificato ma non ha proposto niente
    seconds: float
    tokens_out: int
    lint_ok: bool | None = None  # php -l sui file PHP toccati (None: non controllato)
    error: str = ""


@dataclass
class ModelReport:
    label: str
    outcomes: list[Outcome] = field(default_factory=list)


def php_lint(files_: dict[str, str]) -> bool | None:
    """`php -l` nella sandbox (immagine con php-cli), se Docker c'è."""
    php = {p: c for p, c in files_.items() if p.endswith(".php")}
    if not php or not shutil.which("docker"):
        return None
    with tempfile.TemporaryDirectory() as tmp:
        for path, content in php.items():
            Path(tmp, path).parent.mkdir(parents=True, exist_ok=True)
            Path(tmp, path).write_text(content)
        script = 'for f in "$@"; do php -l "$f" >/dev/null || s=1; done; exit ${s:-0}'
        out = subprocess.run(
            ["docker", "run", "--rm", "--network", "none", "-v", f"{tmp}:/work", "-w", "/work",
             get_settings().sandbox_php_image, "sh", "-c", script, "lint", *php],
            capture_output=True, timeout=120,
        )  # fmt: skip
        return out.returncode == 0


async def new_session() -> tuple[async_sessionmaker[AsyncSession], object]:
    engine = create_async_engine(
        "sqlite+aiosqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )

    @event.listens_for(engine.sync_engine, "connect")
    def _fk(conn, _record) -> None:  # noqa: ANN001
        conn.execute("PRAGMA foreign_keys=ON")

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    return async_sessionmaker(engine, expire_on_commit=False), engine


async def run_task(
    provider: OllamaProvider, model: str, think: bool | None, task: Task,
    fixture: Path = FIXTURE, max_steps: int = MAX_STEPS,
) -> Outcome:  # fmt: skip
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / fixture.name
        shutil.copytree(fixture, root)
        maker, engine = await new_session()
        start = time.perf_counter()
        steps = edit_calls = edit_errors = tokens_out = 0
        error, final_text = "", ""
        overlay: dict[str, str] = {}
        try:
            async with maker() as session:
                workspace = Workspace(id=uuid.uuid4(), name=fixture.name, root_path=str(root))
                session.add(workspace)
                await session.commit()
                system = system_prompt(workspace, files.project_summary(root))
                prompt = (
                    f"Il tuo compito:\n{task.prompt}\n\n{EDIT_RULE}\n\n{HANDOFF_RULE}\n\n{ACT_RULE}"
                )
                messages = [ChatMessage("system", system), ChatMessage("user", prompt)]
                tools = [t.schema() for t in WORKSPACE_TOOLS if t.name in TOOLS]
                ctx = ToolContext(workspace, session, None, overlay)
                while steps < max_steps:
                    steps += 1
                    text: list[str] = []
                    calls: list[ToolCall] = []
                    produced: list[str] = []
                    checked_at = 0
                    async for ev in provider.chat_stream(
                        model, messages, think=think, tools=tools,
                        num_ctx=get_settings().agent_num_ctx,
                    ):  # fmt: skip
                        if isinstance(ev, TextDelta | ThinkingDelta):
                            if isinstance(ev, TextDelta):
                                text.append(ev.text)
                            produced.append(ev.text)
                            # Come nell'app: un ciclo (anche nel ragionamento) ferma la risposta.
                            size = sum(map(len, produced))
                            if size - checked_at >= CHECK_EVERY_CHARS:
                                checked_at = size
                                if loop := repeating("".join(produced)):
                                    raise ProviderError(f"fermato: {loop}")
                        elif isinstance(ev, ToolCallDelta):
                            calls.append(ev.call)
                        elif isinstance(ev, Usage):
                            tokens_out += ev.tokens_out or 0
                    content = "".join(text)
                    if not calls:
                        calls = extract_text_tool_calls(content, TOOL_NAMES)
                    messages.append(ChatMessage("assistant", "" if calls else content,
                                                tool_calls=tuple(calls)))  # fmt: skip
                    if not calls:
                        final_text = content
                        break
                    for call in calls:
                        result = await run_tool(ctx, call.name, call.arguments)
                        if call.name in EDIT_TOOLS:
                            edit_calls += 1
                            edit_errors += result.is_error
                        messages.append(ChatMessage("tool", result.for_model(),
                                                    tool_name=call.name, tool_call_id=call.id))  # fmt: skip
        except ProviderError as exc:
            error = str(exc)[:200]
        finally:
            await engine.dispose()  # type: ignore[attr-defined]
        # Le proposte stanno nell'overlay (file → contenuto dopo le modifiche, nell'ordine).
        final = {
            p.relative_to(root).as_posix(): p.read_text(errors="replace")
            for p in root.rglob("*") if p.is_file()
        }  # fmt: skip
        final.update(overlay)
        told = not overlay and bool(re.search(r"(modificat|corrett|aggiunt|rimoss|creat|sostituit)",
                                              final_text, re.I))  # fmt: skip
        passed = not error and bool(overlay) and task.check(final)
        lint = await asyncio.to_thread(
            php_lint, {p: final[p] for p in overlay if p.endswith(".php")}
        )
        if lint is False:
            passed = False
        return Outcome(task, passed, steps, edit_calls, edit_errors, told,
                       time.perf_counter() - start, tokens_out, lint, error)  # fmt: skip


async def warm_up(provider: OllamaProvider, model: str, think: bool | None) -> None:
    """A vuoto: carica il modello senza contare il caricamento."""
    try:
        async for _ in provider.chat_stream(model, [ChatMessage("user", "ok")], think=think):
            pass
    except ProviderError as exc:
        print(f"  non parte: {exc}", flush=True)


async def run_model(provider: OllamaProvider, label: str, tasks: list[Task]) -> ModelReport:
    model, _, flag = label.partition("+")
    think = True if flag == "think" else (False if "qwen3" in model.lower() else None)
    report = ModelReport(label)
    await warm_up(provider, model, think)
    for task in tasks:
        outcome = await run_task(provider, model, think, task)
        report.outcomes.append(outcome)
        mark = "ok " if outcome.passed else "NO "
        extra = f" ERRORE {outcome.error[:80]}" if outcome.error else ""
        print(f"  {mark}{task.name:<11} passi {outcome.steps:>2} · modifiche "
              f"{outcome.edit_calls - outcome.edit_errors}/{outcome.edit_calls}"
              f"{' · raccontato' if outcome.told else ''}"
              f"{' · php -l KO' if outcome.lint_ok is False else ''}"
              f" · {outcome.seconds:.0f} s{extra}", flush=True)  # fmt: skip
    return report


def render(reports: list[ModelReport], tasks: list[Task]) -> str:
    def stats(r: ModelReport) -> dict:
        o = r.outcomes
        calls = sum(x.edit_calls for x in o)
        return {
            "passed": sum(x.passed for x in o), "calls": calls,
            "errors": sum(x.edit_errors for x in o), "told": sum(x.told for x in o),
            "seconds": sum(x.seconds for x in o) / max(1, len(o)),
            "tokens": sum(x.tokens_out for x in o) / max(1, len(o)),
            "lint_ko": sum(x.lint_ok is False for x in o), "failed": sum(bool(x.error) for x in o),
        }  # fmt: skip

    rows = sorted(reports, key=lambda r: (-stats(r)["passed"], stats(r)["seconds"]))
    lines = [
        "# Code editing benchmark — local models",
        "",
        f"Run on {date.today().isoformat()} with `backend/scripts/bench_edits.py` on "
        f"`examples/edit-bench`: {len(tasks)} fixing tasks, up to {MAX_STEPS} steps with "
        "the real tools and the work table's instructions; one repetition (results vary a little "
        "from run to run). A task succeeds if the proposals, once applied, pass the check (and "
        "`php -l` for PHP files).",
        "",
        "| Model | Passed | Edits succeeded/tried | Only described | php -l failed | Average time | "
        "Average output tokens |",
        "|---|---|---|---|---|---|---|",
    ]
    for r in rows:
        s = stats(r)
        lines.append(
            f"| `{r.label}` | **{s['passed']}/{len(r.outcomes)}** | {s['calls'] - s['errors']}/"
            f"{s['calls']} | {s['told']} | {s['lint_ko']} | {s['seconds']:.0f} s | "
            f"{s['tokens']:.0f} |" + (f" (errors: {s['failed']})" if s["failed"] else "")
        )
    lines += ["", "## By task", "", "| Task | " + " | ".join(f"`{r.label}`" for r in rows) + " |",
              "|---|" + "---|" * len(rows)]  # fmt: skip
    for i, task in enumerate(tasks):
        cells = []
        for r in rows:
            o = r.outcomes[i]
            cells.append(("✅" if o.passed else "❌") + (" descr." if o.told else "")
                         + (" lint" if o.lint_ok is False else ""))  # fmt: skip
        lines.append(f"| {task.name} | " + " | ".join(cells) + " |")
    best = [r.label for r in rows if stats(r)["passed"]]
    lines += [
        "",
        "## Suggested order for the Auto ladder (agents that edit)",
        "",
        "From the lightest that succeeds to the most capable: models that almost never propose "
        "correct changes are no use as rungs for agents that edit.",
        "",
        *(f"{n}. `{label}`" for n, label in enumerate(
            sorted(best, key=lambda lb: next(stats(r)["seconds"] for r in rows if r.label == lb)), 1
        )),
    ]  # fmt: skip
    return "\n".join(lines) + "\n"


async def main(args: list[str]) -> None:
    quick = "--quick" in args
    labels = [a for a in args if not a.startswith("--")] or DEFAULT_MODELS
    tasks = TASKS[:2] if quick else TASKS
    provider = OllamaProvider(get_settings().ollama_url)
    reports: list[ModelReport] = []
    try:
        for label in labels:
            print(f"=== {label}", flush=True)
            reports.append(await run_model(provider, label, tasks))
    finally:
        await provider.aclose()
    if not quick:
        OUTPUT.write_text(render(reports, tasks))
        print(f"\nScritto {OUTPUT}")
    else:
        print("\n" + render(reports, tasks))


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1:]))
