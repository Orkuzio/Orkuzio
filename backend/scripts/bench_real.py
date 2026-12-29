# ruff: noqa: E501 — tabella dei compiti e del rapporto più leggibile su righe lunghe
"""Benchmark su un progetto vero: il backend di ORKUZIO stesso, con un guasto introdotto apposta.

Diverso da bench_edits (piccoli file di esempio): qui i file sono centinaia. Ogni compito si prova
due volte: con il solo sintomo, come lo scriverebbe un utente (il modello deve trovare il punto),
e dicendo anche il file. Ogni compito rimette un solo difetto in una copia del codice; è riuscito se, con le
modifiche proposte, passano i test veri di quel modulo. I test si riprendono sempre
dall'originale: modificarli non vale. Girano senza rete e senza poter scrivere fuori dalla copia.

I guasti sono piccoli (una riga) e inventati: misurano «trovare e correggere», non lo sviluppo di
una funzione nuova.

Uso (dalla cartella backend; usa la GPU, nessun modello cloud):
    .venv/bin/python -m scripts.bench_real --check          # i guasti fanno fallire i test?
    .venv/bin/python -m scripts.bench_real                  # modelli di default
    .venv/bin/python -m scripts.bench_real qwen3:8b
Il risultato va in docs/BENCHMARK_REAL.md.
"""

import asyncio
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from app.config import get_settings
from app.llm.ollama import OllamaProvider
from scripts.bench_edits import ModelReport, Task, run_task, warm_up

BACKEND = Path(__file__).resolve().parents[1]
OUTPUT = BACKEND.parent / "docs" / "BENCHMARK_REAL.md"
DEFAULT_MODELS = ["qwen3:8b", "qwen3:8b+think", "mistral-small:24b", "gpt-oss:20b"]


@dataclass(frozen=True)
class Fault:
    name: str
    path: str  # relativo a backend/
    good: str
    bad: str
    tests: str
    prompt: str


FAULTS = [
    Fault("due today", "app/services/task_order.py", "    if left <= 0:\n        return 0", "    if left < 0:\n        return 0",
          "tests/test_task_order.py",
          "Un'attività che scade oggi dovrebbe andare in cima alla fila come una critica, invece resta dietro. Quelle già scadute vanno bene."),
    Fault("GPU context", "app/llm/gpu_fit.py", "fitting[-1] if fitting", "fitting[0] if fitting",
          "tests/test_gpu_fit.py",
          "Per i modelli locali il contesto calcolato in base alla memoria della GPU è sempre il più piccolo, anche quando la scheda ne reggerebbe uno molto più grande."),
    Fault("error backoff", "app/runtime/model_health.py", "TRANSIENT_S * 2 ** (count - 1)", "TRANSIENT_S * count",
          "tests/test_model_health.py",
          "Quando un modello dà errori temporanei di fila, l'attesa prima di riprovarlo dovrebbe raddoppiare ogni volta (2, 4, 8, 16 minuti), invece cresce troppo piano."),
    Fault("ambiguous edit", "app/services/proposals.py", "    if len(hits) != 1:\n        return None\n    i = hits[0]", "    if not hits:\n        return None\n    i = hits[0]",
          "tests/test_proposals.py",
          "Se il testo da sostituire ha l'indentazione sbagliata e compare in due punti del file, la proposta di modifica cambia il primo senza dire niente. Deve rifiutare, perché il punto è ambiguo."),
    Fault("attempt limit", "app/runtime/limits.py", "if limit and used >= limit else None", "if limit and used > limit else None",
          "tests/test_limits.py",
          "Con un massimo di 3 tentativi per compito, ne parte anche un quarto."),
    Fault("expected failures", "app/sandbox/test_output.py", "if match is None or EXPECTED_FAILURE.search(lines[i - 1]):", "if match is None:",
          "tests/test_autocheck.py",
          "Nel riassunto dei test falliti compaiono anche quelli segnati TODO o SKIP, che sono fallimenti previsti e non vanno riportati."),
    Fault("name in command", "app/tools/command_names.py", 'rf"(?<![\\w-]){re.escape(wrong)}(?![\\w-])", lambda', 'rf"(?<![\\w-]){re.escape(wrong)}", lambda',
          "tests/test_command_names.py",
          "Quando si corregge un nome scritto male in un comando, vengono cambiati anche i nomi più lunghi che cominciano allo stesso modo. Si deve sostituire solo il nome intero."),
    Fault("empty ladder", "app/services/writer_policy.py", "if r.model not in excluded] or ladder", "if r.model not in excluded]",
          "tests/test_writer_policy.py",
          "Se l'utente esclude dalla scrittura tutti i modelli della scala, non ne resta nessuno e il lavoro si ferma. In quel caso deve valere la scala intera."),
]  # fmt: skip


def build(root: Path, fault: Fault | None) -> None:
    """La copia del codice (solo app e test), con il guasto."""
    for name in ("app", "tests"):
        shutil.copytree(BACKEND / name, root / name, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))  # fmt: skip
    shutil.copy(BACKEND / "pyproject.toml", root)
    if fault:
        target = root / fault.path
        source = target.read_text()
        if source.count(fault.good) != 1:
            raise SystemExit(f"{fault.name}: il punto da guastare non è unico in {fault.path}")
        target.write_text(source.replace(fault.good, fault.bad))


def tests_pass(fault: Fault, changed: dict[str, str]) -> tuple[bool, str]:
    """I test del modulo sulla copia guasta più le modifiche (quelle ai test non contano)."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "backend"
        root.mkdir()
        build(root, fault)
        for path, content in changed.items():
            target = (root / path).resolve()
            if path.startswith("app/") and target.is_relative_to(root.resolve()):
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(content)
        try:
            out = subprocess.run(
                ["bwrap", "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc", "--tmpfs", "/tmp",
                 "--bind", tmp, tmp, "--unshare-net", "--unshare-pid", "--die-with-parent",
                 "--chdir", str(root), str(BACKEND / ".venv/bin/python"), "-m", "pytest", "-q",
                 "-p", "no:cacheprovider", fault.tests],
                capture_output=True, text=True, timeout=120,
            )  # fmt: skip
        except subprocess.TimeoutExpired:
            return False, "timeout"
        return out.returncode == 0, out.stdout[-600:]


def check_faults() -> bool:
    ok = True
    for fault in FAULTS:
        source = (BACKEND / fault.path).read_text().replace(fault.good, fault.bad)
        broken, _ = tests_pass(fault, {})
        fixed, tail = tests_pass(fault, {fault.path: source.replace(fault.bad, fault.good)})
        good = not broken and fixed
        ok &= good
        print(f"{'ok ' if good else 'NO '} {fault.name}: guasto passa={broken}, corretto passa={fixed}"
              + ("" if fixed else f"\n{tail}"), flush=True)  # fmt: skip
    return ok


async def run_model(provider: OllamaProvider, label: str, named: bool) -> ModelReport:
    model, _, flag = label.partition("+")
    think = True if flag == "think" else (False if "qwen3" in model.lower() else None)
    report = ModelReport(label)
    await warm_up(provider, model, think)
    for fault in FAULTS:
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "backend"
            source.mkdir()
            build(source, fault)
            before = {p.relative_to(source).as_posix(): p.read_text(errors="replace")
                      for p in source.rglob("*") if p.is_file()}  # fmt: skip

            def check(final: dict[str, str], fault: Fault = fault, before: dict = before) -> bool:
                changed = {p: c for p, c in final.items() if before.get(p) != c}
                return tests_pass(fault, changed)[0]

            outcome = await run_task(
                provider, model, think, Task(fault.name, fault.prompt + (f" Il punto è in {fault.path}." if named else ""), check),
                fixture=source, max_steps=get_settings().agent_max_steps,
            )  # fmt: skip
        report.outcomes.append(outcome)
        print(f"  {'ok ' if outcome.passed else 'NO '}{fault.name:<18} passi {outcome.steps:>2} · modifiche "
              f"{outcome.edit_calls - outcome.edit_errors}/{outcome.edit_calls}"
              f"{' · raccontato' if outcome.told else ''} · {outcome.seconds:.0f} s"
              f"{' ERRORE ' + outcome.error[:80] if outcome.error else ''}", flush=True)  # fmt: skip
    return report


def mean(values: list[float]) -> float:
    return sum(values) / max(1, len(values))


def passed(report: ModelReport) -> int:
    return sum(o.passed for o in report.outcomes)


def tables(title: str, reports: list[ModelReport]) -> list[str]:
    rows = sorted(reports, key=lambda r: (-passed(r), mean([o.seconds for o in r.outcomes])))
    lines = [f"## {title}", "", "| Model | Fixed | No change proposed | Average steps | Average time |",
             "|---|---|---|---|---|"]  # fmt: skip
    for r in rows:
        o = r.outcomes
        lines.append(f"| `{r.label}` | **{passed(r)}/{len(o)}** | {sum(x.edit_calls == x.edit_errors for x in o)} | "
                     f"{mean([x.steps for x in o]):.0f} | {mean([x.seconds for x in o]):.0f} s |")  # fmt: skip
    lines += ["", "| Task | " + " | ".join(f"`{r.label}`" for r in rows) + " |", "|---|" + "---|" * len(rows)]  # fmt: skip
    for i, fault in enumerate(FAULTS):
        cells = []
        for r in rows:
            x = r.outcomes[i]
            why = " error" if x.error else " no change" if x.edit_calls == x.edit_errors else " wrong fix"  # fmt: skip
            cells.append("✅" if x.passed else "❌" + why)
        lines.append(f"| {fault.name} | " + " | ".join(cells) + " |")
    return [*lines, ""]


def render(symptom: list[ModelReport], named: list[ModelReport]) -> str:
    files = sum(1 for d in ("app", "tests") for _ in (BACKEND / d).rglob("*.py"))
    return "\n".join([
        "# Real project benchmark — local models",
        "",
        f"Run on {date.today().isoformat()} with `backend/scripts/bench_real.py` on a copy of ORKUZIO's own backend "
        f"({files} Python files). Each of the {len(FAULTS)} tasks puts one small fault back into the code. The request, in "
        "Italian, describes the symptom; the second table also names the file. A task succeeds if the module's real tests "
        "pass with the proposed changes; changes to the tests do not count. One agent, one repetition.",
        "",
        *tables("Symptom only: the model has to find the place", symptom),
        *tables("Symptom and file", named),
    ])  # fmt: skip


async def main(args: list[str]) -> None:
    if "--check" in args:
        raise SystemExit(0 if await asyncio.to_thread(check_faults) else 1)
    provider = OllamaProvider(get_settings().ollama_url)
    symptom: list[ModelReport] = []
    named: list[ModelReport] = []
    try:
        for label in args or DEFAULT_MODELS:
            for reports, with_file in ((symptom, False), (named, True)):
                print(f"=== {label}{' · con il file' if with_file else ''}", flush=True)
                reports.append(await run_model(provider, label, with_file))
    finally:
        await provider.aclose()
    OUTPUT.write_text(render(symptom, named))
    print(f"\nScritto {OUTPUT}")


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1:]))
