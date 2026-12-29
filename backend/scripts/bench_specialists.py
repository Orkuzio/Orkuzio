"""Benchmark degli specialisti su examples/energy-demo (evoluzione specialisti, punto 8).

Stesso modello locale, stessi strumenti, stessa richiesta: cambia solo lo specialista. Il compito
è il bug voluto del modulo Budget (l'IVA viene sottratta invece che aggiunta). Ogni tentativo gira
su una copia temporanea del progetto; le modifiche proposte (propose_edit) vengono applicate alla
copia e la correzione è verificata *eseguendo* il codice con Node (niente dipendenze da scaricare):
computeTotal deve dare 30.500 e summarize un'IVA di 5.500 sulle righe del test. Modificare il
test non vale.

Non scrive nel database: gli specialisti vengono dai predefiniti in codice, gli strumenti sono
quelli in sola lettura del workspace più propose_edit gestito qui.

Uso (dalla cartella backend):
    .venv/bin/python -m scripts.bench_specialists                 # coding e angular, 3 tentativi
    .venv/bin/python -m scripts.bench_specialists --runs 5 --model qwen3:8b coding angular
Il risultato va in docs/BENCHMARK_SPECIALISTS.md.
"""

import argparse
import asyncio
import json
import shutil
import subprocess
import tempfile
import time
import uuid
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from app.agents import specialists as registry
from app.agents.profiles import profile_of
from app.agents.specialists import BUILTIN, SpecialistInfo
from app.agents.text_tool_calls import extract_text_tool_calls
from app.config import get_settings
from app.db.models import Workspace
from app.llm.base import ChatMessage, ProviderError, TextDelta, ToolCall, ToolCallDelta
from app.llm.ollama import OllamaProvider
from app.services.chat import system_prompt
from app.services.proposals import ProposalError, replace_once
from app.tools.base import ToolContext
from app.tools.workspace_tools import WORKSPACE_TOOLS, run_tool
from app.workspace import files

REPO = Path(__file__).resolve().parents[2]
DEMO = REPO / "examples" / "energy-demo"
OUTPUT = REPO / "docs" / "BENCHMARK_SPECIALISTS.md"
SERVICE = "src/app/budget/budget.service.ts"
SPEC = "src/app/budget/budget.service.spec.ts"
READ_ONLY = {"list_dir", "read_file", "search", "project_summary"}
MAX_TURNS = 10
TASK = (
    "Il test «aggiunge l'IVA al totale» del modulo Budget fallisce: il totale non torna. "
    "Trova la causa e correggila con una modifica al codice."
)

CHECK = """
const lines = [
  { unitPriceCents: 10000, quantity: 2 },
  { unitPriceCents: 5000, quantity: 1 },
];
const s = new BudgetService();
const total = s.computeTotal(lines);
const vat = s.summarize(lines).vatCents;
console.log(JSON.stringify({ total, vat }));
"""


def load_builtin() -> None:
    """Registro con i soli predefiniti (senza database)."""
    registry._registry.clear()
    for spec in BUILTIN:
        registry._registry[spec["slug"]] = SpecialistInfo(
            slug=spec["slug"],
            name=spec["name"],
            base_profile=spec.get("base_profile") or spec["slug"],
            instructions=spec.get("instructions") or "",
            model="auto",
            version=1,
            enabled=True,
            stacks=tuple(spec.get("stacks") or ()),
            skills=tuple(spec.get("skills") or ()),
            notes=spec.get("notes") or "",
        )


def find_node() -> str:
    """Un Node ≥ 22 (serve --experimental-strip-types): PATH, poi le versioni di nvm."""
    candidates = [
        shutil.which("node") or "",
        *sorted(map(str, Path.home().glob(".nvm/versions/node/*/bin/node")), reverse=True),
    ]
    for node in filter(None, candidates):
        out = subprocess.run([node, "--version"], capture_output=True, text=True)
        if out.returncode == 0 and int(out.stdout.strip().lstrip("v").split(".")[0]) >= 22:
            return node
    raise SystemExit("Serve Node 22 o più recente per verificare le correzioni")


def verify(root: Path) -> tuple[bool, str]:
    """Esegue il servizio corretto con Node (tipi rimossi) e controlla i numeri."""
    if (root / SPEC).read_text() != (DEMO / SPEC).read_text():
        return False, "changed the test"
    money = (root / "src/app/shared/money.ts").read_text().replace("export ", "")
    service = "\n".join(
        line
        for line in (root / SERVICE).read_text().splitlines()
        if not line.startswith("import ") and not line.strip().startswith("@Injectable")
    ).replace("export class", "class")
    script = root / "check.ts"
    script.write_text(f"{money}\n{service}\n{CHECK}")
    out = subprocess.run(
        [find_node(), "--experimental-strip-types", "--no-warnings", str(script)],
        capture_output=True,
        text=True,
        timeout=20,
    )
    if out.returncode != 0:
        return False, "does not compile: " + out.stderr.strip().splitlines()[-1][:120]
    got = json.loads(out.stdout.strip().splitlines()[-1])
    if got == {"total": 30500, "vat": 5500}:
        return True, "total 30,500, VAT 5,500"
    return False, f"total {got['total']}, VAT {got['vat']}"


@dataclass
class Attempt:
    ok: bool
    reason: str
    seconds: float
    turns: int
    tools: list[str] = field(default_factory=list)
    edits: int = 0
    failures: list[str] = field(default_factory=list)


def apply_edit(root: Path, call: ToolCall, failures: list[str]) -> str:
    """Come propose_edit, ma applicata subito alla copia (stessa `replace_once` dell'app)."""
    path = str(call.arguments.get("path") or "")
    target = (root / path).resolve()
    if not target.is_relative_to(root) or not target.is_file():
        failures.append(f"{path}: file inesistente")
        return f"Errore: il file {path} non esiste"
    before = target.read_text()
    try:
        after = replace_once(
            before,
            str(call.arguments.get("old_text") or ""),
            str(call.arguments.get("new_text") or ""),
        )
    except ProposalError as exc:
        failures.append(repr(str(call.arguments.get("old_text") or ""))[:200])
        return f"Errore: {exc}"
    target.write_text(after)
    return f"Proposta creata per {path} (in questo test viene applicata subito)."


async def attempt(provider: OllamaProvider, model: str, slug: str) -> Attempt:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "energy-demo"
        shutil.copytree(DEMO, root)
        workspace = Workspace(id=uuid.uuid4(), name="energy-demo", root_path=str(root))
        profile = profile_of(slug)
        spec = registry.get_specialist(slug)
        assert spec is not None
        system = "\n\n".join(
            [
                system_prompt(workspace, files.project_summary(str(root))),
                f"Lavori come {spec.name}.",
                profile.instructions,
            ]
        )
        tools = [t for t in WORKSPACE_TOOLS if t.name in READ_ONLY or t.name == "propose_edit"]
        schemas = [t.schema() for t in tools]
        names = {t.name for t in tools}
        ctx = ToolContext(workspace=workspace, session=None, conversation_id=None)  # type: ignore[arg-type]
        messages = [ChatMessage("system", system), ChatMessage("user", TASK)]
        result = Attempt(False, "nessuna modifica", 0.0, 0)
        start = time.perf_counter()
        for turn in range(1, MAX_TURNS + 1):
            result.turns = turn
            text: list[str] = []
            calls: list[ToolCall] = []
            try:
                async for event in provider.chat_stream(
                    model, messages, think=False, tools=schemas,
                    num_ctx=get_settings().agent_num_ctx,
                ):  # fmt: skip
                    if isinstance(event, TextDelta):
                        text.append(event.text)
                    elif isinstance(event, ToolCallDelta):
                        calls.append(event.call)
            except ProviderError as exc:
                result.reason = f"errore del modello: {exc}"[:120]
                break
            if not calls:
                calls = extract_text_tool_calls("".join(text), names)
            if not calls:
                break  # risposta finale
            messages.append(ChatMessage("assistant", "".join(text), tool_calls=tuple(calls)))
            for call in calls:
                result.tools.append(call.name)
                if call.name == "propose_edit":
                    result.edits += 1
                    content = apply_edit(root, call, result.failures)
                elif call.name in READ_ONLY:
                    try:
                        content = (await run_tool(ctx, call.name, call.arguments)).content
                    except Exception as exc:  # noqa: BLE001 - l'errore torna al modello
                        content = f"Errore: {exc}"
                else:
                    content = f"Lo strumento {call.name} non è disponibile"
                messages.append(
                    ChatMessage("tool", content, tool_name=call.name, tool_call_id=call.id)
                )
        result.seconds = time.perf_counter() - start
        if result.edits:
            result.ok, result.reason = verify(root)
        return result


def render(model: str, results: dict[str, list[Attempt]]) -> str:
    lines = [
        "# Specialists benchmark — energy-demo",
        "",
        f"Run on {date.today().isoformat()} with `backend/scripts/bench_specialists.py`, "
        f"local model `{model}` (without reasoning), at most {MAX_TURNS} turns. "
        "Same tools (reading + propose_edit) and same request; only the specialist changes. "
        "The fix is verified by running the service with Node on the test's data.",
        "",
        f"Request (in Italian): «{TASK}»",
        "",
        "| Specialist | Solved | Average time | Average turns | Average tools |",
        "|---|---|---|---|---|",
    ]
    for slug, attempts in results.items():
        n = len(attempts)
        ok = sum(a.ok for a in attempts)
        lines.append(
            f"| {registry.get_specialist(slug).name} | {ok}/{n} | "  # type: ignore[union-attr]
            f"{sum(a.seconds for a in attempts) / n:.1f} s | "
            f"{sum(a.turns for a in attempts) / n:.1f} | "
            f"{sum(len(a.tools) for a in attempts) / n:.1f} |"
        )
    lines += ["", "## Attempts", ""]
    for slug, attempts in results.items():
        for i, a in enumerate(attempts, 1):
            mark = "✅" if a.ok else "❌"
            lines.append(
                f"- {slug} #{i} {mark} {a.reason} · {a.seconds:.1f} s · {a.turns} turns · "
                f"{', '.join(a.tools) or 'no tools'}"
            )
    lines += [
        "",
        "Results vary from run to run: with few attempts, a difference of one is not significant.",
        "",
    ]
    return "\n".join(lines)


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("specialists", nargs="*", default=["coding", "angular"])
    parser.add_argument("--model", default="qwen3:8b")
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--no-write", action="store_true")
    args = parser.parse_args()
    load_builtin()
    provider = OllamaProvider(get_settings().ollama_url)
    results: dict[str, list[Attempt]] = {}
    try:
        for slug in args.specialists:
            results[slug] = []
            for i in range(1, args.runs + 1):
                a = await attempt(provider, args.model, slug)
                results[slug].append(a)
                mark = "ok " if a.ok else "NO "
                print(f"{mark}{slug} #{i}: {a.reason} · {a.seconds:.1f}s · {a.tools}", flush=True)
                for failure in a.failures:
                    print(f"     old_text rifiutato: {failure}", flush=True)
    finally:
        await provider.aclose()
    report = render(args.model, results)
    print(report)
    if not args.no_write:
        OUTPUT.write_text(report)


if __name__ == "__main__":
    asyncio.run(main())
