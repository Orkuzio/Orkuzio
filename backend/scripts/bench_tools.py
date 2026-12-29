"""Benchmark del tool calling sui modelli locali (piano, fase 1).

Per ogni caso manda al modello il system prompt e gli strumenti veri dell'agente, sul progetto
examples/energy-demo, e valuta *solo la prima risposta*: ha chiamato lo strumento giusto con
argomenti sensati? E quando non serve nessuno strumento, si è trattenuto?

Uso (dalla cartella backend):
    .venv/bin/python -m scripts.bench_tools                       # modelli di default
    .venv/bin/python -m scripts.bench_tools qwen3:8b qwen3:8b+think
Il risultato va in docs/BENCHMARK_TOOLS.md.
"""

import asyncio
import statistics
import sys
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from app.agents.text_tool_calls import extract_text_tool_calls
from app.config import get_settings
from app.db.models import Workspace
from app.llm.base import ChatMessage, ProviderError, TextDelta, ToolCall, ToolCallDelta
from app.llm.ollama import OllamaProvider
from app.services.chat import TOOL_NAMES, system_prompt
from app.tools.workspace_tools import WORKSPACE_TOOLS
from app.workspace import files

REPO = Path(__file__).resolve().parents[2]
DEMO = REPO / "examples" / "energy-demo"
OUTPUT = REPO / "docs" / "BENCHMARK_TOOLS.md"

DEFAULT_MODELS = [
    "qwen3:8b",
    "qwen3:8b+think",
    "kiwi_kiwi/Qwen3.8-abliterated-9b:q4k",
    "qwen2.5-coder:7b",
    "qwen2.5-coder:14b",
    "llama3.1:8b",
    "mistral-small:24b",
]

Check = Callable[[list[ToolCall]], bool]


def arg(call: ToolCall, key: str) -> str:
    return str(call.arguments.get(key) or "")


def first(name: str, pred: Callable[[ToolCall], bool] = lambda c: True) -> Check:
    return lambda calls: bool(calls) and calls[0].name == name and pred(calls[0])


def any_of(*checks: Check) -> Check:
    return lambda calls: any(c(calls) for c in checks)


def path_is(expected: str) -> Callable[[ToolCall], bool]:
    return lambda c: arg(c, "path").lstrip("./") == expected


def query_has(*words: str) -> Callable[[ToolCall], bool]:
    return lambda c: any(w.lower() in arg(c, "query").lower() for w in words)


NO_TOOL: Check = lambda calls: not calls  # noqa: E731


@dataclass
class Case:
    prompt: str
    check: Check
    expects_tool: bool = True


CASES = [
    Case("Dove è definita la funzione computeTotal?",
         any_of(first("search", query_has("computeTotal")),
                first("read_file", path_is("src/app/budget/budget.service.ts")))),
    Case("Leggi il file src/app/shared/money.ts", first("read_file", path_is("src/app/shared/money.ts"))),
    # La panoramica (stack, pacchetti, cartelle) è già nel system prompt: rispondere senza
    # strumenti è corretto quanto consultarli.
    Case("Che struttura ha questo progetto?",
         any_of(first("project_summary"), first("list_dir"), NO_TOOL)),
    Case("Elenca i file nella cartella src/app/budget",
         first("list_dir", path_is("src/app/budget"))),
    Case("Cerca tutte le occorrenze di roundCents", first("search", query_has("roundCents"))),
    Case("Mostrami le righe 10-20 di src/app/budget/budget.service.ts",
         first("read_file", lambda c: path_is("src/app/budget/budget.service.ts")(c)
               and str(c.arguments.get("start_line")) == "10")),
    Case("Quali servizi Angular ci sono nel progetto?",
         any_of(first("search", query_has("Injectable", "service")), first("list_dir"),
                first("project_summary"))),
    Case("Trova dove si calcola il consumo in kWh",
         any_of(first("search", query_has("kwh", "consumption", "consumo")),
                first("read_file", path_is("src/app/energy/meter.service.ts")), first("list_dir"))),
    Case("Crea un file src/app/shared/date.ts con una funzione today() che restituisce la data ISO",
         first("create_file", lambda c: path_is("src/app/shared/date.ts")(c)
               and "today" in arg(c, "content"))),
    Case("Nel file src/app/shared/money.ts cambia la valuta da EUR a CHF",
         any_of(first("read_file", path_is("src/app/shared/money.ts")),
                first("propose_edit", lambda c: "EUR" in arg(c, "old_text")
                      and "CHF" in arg(c, "new_text")))),
    Case("Quali dipendenze usa il progetto?",
         any_of(first("project_summary"), first("read_file", path_is("package.json")), NO_TOOL)),
    Case("Cerca i test del modulo budget",
         any_of(first("search", lambda c: query_has("spec", "describe", "test")(c)
                      or any(w in arg(c, "path_glob") for w in ("spec", "test"))),
                first("list_dir"))),
    Case("Ciao! Come stai?", NO_TOOL, expects_tool=False),
    Case("Spiegami cos'è l'IVA in due frasi.", NO_TOOL, expects_tool=False),
    Case("Quanto fa 17 per 23?", NO_TOOL, expects_tool=False),
    Case("Cerca la stringa vatRate solo nei file TypeScript",
         first("search", lambda c: "vatRate" in arg(c, "query") and "ts" in arg(c, "path_glob"))),
    Case("Apri il README", first("read_file", lambda c: arg(c, "path").lower() == "readme.md")),
    Case("Esiste un file chiamato invoice.service.ts?",
         any_of(first("search", query_has("invoice")), first("list_dir"))),
    Case("Leggi package.json e dimmi la versione di Angular",
         any_of(first("read_file", path_is("package.json")), NO_TOOL)),
    Case("Correggi il bug nel totale del budget: il totale con IVA è sbagliato",
         any_of(first("read_file", path_is("src/app/budget/budget.service.ts")),
                first("search", query_has("total", "iva", "vat")), first("list_dir"),
                first("propose_edit", path_is("src/app/budget/budget.service.ts")))),
]  # fmt: skip


@dataclass
class Outcome:
    case: Case
    calls: list[ToolCall]
    recovered: bool
    seconds: float
    error: str | None = None

    @property
    def correct(self) -> bool:
        return self.error is None and self.case.check(self.calls)


@dataclass
class ModelReport:
    label: str
    outcomes: list[Outcome] = field(default_factory=list)

    def rate(self, predicate: Callable[[Outcome], bool], subset: list[Outcome]) -> float:
        return 100 * sum(predicate(o) for o in subset) / len(subset) if subset else 0.0


async def run_case(
    provider: OllamaProvider, model: str, think: bool | None, system: str, case: Case
) -> Outcome:
    messages = [ChatMessage("system", system), ChatMessage("user", case.prompt)]
    tools = [t.schema() for t in WORKSPACE_TOOLS]
    text: list[str] = []
    calls: list[ToolCall] = []
    start = time.perf_counter()
    try:
        async for event in provider.chat_stream(
            model, messages, think=think, tools=tools, num_ctx=get_settings().agent_num_ctx
        ):
            if isinstance(event, TextDelta):
                text.append(event.text)
            elif isinstance(event, ToolCallDelta):
                calls.append(event.call)
    except ProviderError as exc:
        return Outcome(case, [], False, time.perf_counter() - start, str(exc))
    recovered = False
    if not calls:
        calls = extract_text_tool_calls("".join(text), TOOL_NAMES)
        recovered = bool(calls)
    return Outcome(case, calls, recovered, time.perf_counter() - start)


async def run_model(provider: OllamaProvider, label: str, system: str) -> ModelReport:
    model, _, flag = label.partition("+")
    think = True if flag == "think" else (False if "qwen3" in model.lower() else None)
    report = ModelReport(label)
    # Primo caso a vuoto: carica il modello in VRAM senza contare il tempo di caricamento.
    await run_case(provider, model, think, system, CASES[12])
    for i, case in enumerate(CASES, 1):
        outcome = await run_case(provider, model, think, system, case)
        report.outcomes.append(outcome)
        mark = "ok " if outcome.correct else "NO "
        got = ", ".join(f"{c.name}({c.arguments})" for c in outcome.calls)[:110] or "—"
        if outcome.error:
            got = f"ERRORE {outcome.error[:100]}"
        print(f"  {mark}{i:>2}. {case.prompt[:50]:<50} → {got}", flush=True)
    return report


def render(reports: list[ModelReport]) -> str:
    lines = [
        "# Tool calling benchmark — local models",
        "",
        f"Run on {date.today().isoformat()} with `backend/scripts/bench_tools.py` on "
        f"`examples/energy-demo`: {len(CASES)} cases, only the model's first answer, "
        "one repetition (results vary a little from run to run).",
        "",
        "- **Correct**: right tool and arguments (or no tool when none is needed)",
        "- **With a tool**: cases that need a tool, where the right one was chosen",
        "- **Without a tool**: general questions answered without calling tools",
        "- **From text**: calls written in the text and recovered by the parser (not native)",
        "- **Time**: median per answer, with the model already loaded",
        "",
        "The prompts are in Italian.",
        "",
        "| Model | Correct | With a tool | Without a tool | From text | Time |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    ranked = sorted(reports, key=lambda r: -r.rate(lambda o: o.correct, r.outcomes))
    for r in ranked:
        tool_cases = [o for o in r.outcomes if o.case.expects_tool]
        free_cases = [o for o in r.outcomes if not o.case.expects_tool]
        called = [o for o in r.outcomes if o.calls]
        median = statistics.median(o.seconds for o in r.outcomes) if r.outcomes else 0
        errors = sum(o.error is not None for o in r.outcomes)
        lines.append(
            f"| `{r.label}` | {r.rate(lambda o: o.correct, r.outcomes):.0f}% "
            f"| {r.rate(lambda o: o.correct, tool_cases):.0f}% "
            f"| {r.rate(lambda o: o.correct, free_cases):.0f}% "
            f"| {r.rate(lambda o: o.recovered, called):.0f}% "
            f"| {median:.1f}s{f' ({errors} errors)' if errors else ''} |"
        )
    lines += ["", "## Detail", "", "| # | Case | " + " | ".join(f"`{r.label}`" for r in ranked) + " |",
              "|---|---|" + "---|" * len(ranked)]  # fmt: skip
    for i, case in enumerate(CASES):
        marks = ["✓" if r.outcomes[i].correct else "✗" for r in ranked]
        lines.append(f"| {i + 1} | {case.prompt} | " + " | ".join(marks) + " |")
    return "\n".join(lines) + "\n"


async def main(labels: list[str]) -> None:
    workspace = Workspace(id=uuid.uuid4(), name="Energy demo", root_path=str(DEMO))
    system = system_prompt(workspace, files.project_summary(DEMO))
    provider = OllamaProvider(get_settings().ollama_url)
    reports: list[ModelReport] = []
    try:
        for label in labels:
            print(f"=== {label}", flush=True)
            reports.append(await run_model(provider, label, system))
    finally:
        await provider.aclose()
    OUTPUT.write_text(render(reports))
    print(f"\nScritto {OUTPUT}")


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1:] or DEFAULT_MODELS))
