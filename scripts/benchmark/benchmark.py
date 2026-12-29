#!/usr/bin/env python3
"""Benchmark reale dell'orchestratore sui progetti di prova (React, Vue, Angular).

Per ogni caso: ripristina il progetto, crea un tavolo nuovo sul suo workspace, manda la
richiesta, aspetta la fine, applica le modifiche proposte, esegue le verifiche e registra tempi,
token, modelli e costo. I risultati vanno in `<root>/benchmark/risultati/<data>.json` e un
riepilogo (con il confronto con l'ultimo giro) in `<root>/benchmark/riepilogo.md`.

Uso:  python3 scripts/benchmark/benchmark.py [--solo react-1 vue] [--modo locale|ibrido]

Solo libreria standard. Il token dell'API si legge da AIORCH_API_TOKEN o dal `.env` del
progetto e non viene mai stampato.
"""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
DEFAULT_ROOT = Path.home() / "Projects" / "test-orchestrator"
CASE_TIMEOUT_S = 25 * 60


def api_token() -> str:
    token = os.environ.get("AIORCH_API_TOKEN", "")
    env = REPO / ".env"
    if not token and env.is_file():
        for line in env.read_text().splitlines():
            if line.startswith("AIORCH_API_TOKEN="):
                token = line.split("=", 1)[1].strip().strip("'\"")
    return token


class Api:
    def __init__(self, base: str) -> None:
        self.base = base.rstrip("/")
        self.headers = {"Content-Type": "application/json"}
        if token := api_token():
            self.headers["Authorization"] = f"Bearer {token}"

    def call(self, method: str, path: str, body: object | None = None, timeout: int = 60):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base + path, data, self.headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as response:
                raw = response.read()
        except urllib.error.HTTPError as exc:
            raise RuntimeError(f"{method} {path} → {exc.code}: {exc.read()[:300].decode()}") from exc
        return json.loads(raw) if raw else None

    def stream(self, path: str, body: object):
        """Eventi SSE (nome, dati) di una richiesta POST, finché il server chiude."""
        req = urllib.request.Request(
            self.base + path, json.dumps(body).encode(), self.headers, method="POST"
        )
        with urllib.request.urlopen(req, timeout=CASE_TIMEOUT_S + 120) as response:
            name, data = "message", []
            for raw in response:
                line = raw.decode().rstrip("\n").rstrip("\r")
                if line.startswith("event:"):
                    name = line[6:].strip()
                elif line.startswith("data:"):
                    data.append(line[5:].lstrip())
                elif not line and data:
                    try:
                        yield name, json.loads("\n".join(data))
                    except json.JSONDecodeError:
                        pass
                    name, data = "message", []


def restore(root: Path, project: str) -> None:
    target = root / project
    shutil.rmtree(target, ignore_errors=True)
    shutil.copytree(root / "originali" / project, target)


def verify(root: Path, project: str) -> dict:
    """Test del progetto (non devono rompersi) e verifiche numerate delle richieste."""
    own = subprocess.run(["npm", "test", "--silent"], cwd=root / project, capture_output=True,
                         text=True, timeout=180)
    checks = subprocess.run(
        ["node", "--experimental-strip-types", "--no-warnings", "--test",
         "--test-reporter=spec", str(root / "verifiche" / f"{project}.test.mjs")],
        capture_output=True, text=True, timeout=180,
    )
    found = {int(m.group(2)): m.group(1) == "✔"
             for m in re.finditer(r"^([✔✖]) (\d+)\.", checks.stdout, re.M)}
    # Per capire un fallimento senza rifare il caso: cosa è cambiato e cosa dicono i test.
    diff = subprocess.run(["diff", "-ru", "-x", "node_modules", "-x", "dist",
                           str(root / "originali" / project), str(root / project)],
                          capture_output=True, text=True, env={**os.environ, "LC_ALL": "C"})
    # Di ogni controllo fallito, l'inizio dell'errore (l'output intero è lungo e ripetitivo).
    failed = {int(m.group(1)): checks.stdout[m.end():m.end() + 700]
              for m in re.finditer(r"^✖ (\d+)\.[^\n]*\n", checks.stdout, re.M)}
    return {"project_tests_ok": own.returncode == 0, "checks": found,
            "diff": diff.stdout[:12000],
            "tests_output": (own.stdout + own.stderr)[-3000:] if own.returncode else "",
            "checks_failed": failed}


def running_now(api: Api) -> bool:
    for team in api.call("GET", "/teams"):
        runs = api.call("GET", f"/teams/{team['id']}/runs?limit=5")
        if any(r["status"] in ("running", "pending") for r in runs):
            return True
    return False


def run_case(api: Api, root: Path, case: dict, workspace: dict, mode: str) -> dict:
    project = case["project"]
    restore(root, project)
    for proposal in api.call("GET", f"/proposals?workspace_id={workspace['id']}&status_filter=pending"):
        api.call("POST", f"/proposals/{proposal['id']}/reject")
    team = api.call("POST", "/teams", {"name": f"Benchmark · {case['id']} · "
                                       f"{datetime.now():%H:%M:%S}", "workspace_id": workspace["id"]})
    seated = sorted(a["name"] for a in team["agents"] if a["seated"])
    record: dict = {"id": case["id"], "project": project, "mode": mode,
                    "privacy": workspace["privacy_policy"], "team": seated}
    started = time.monotonic()
    marks: dict[str, float] = {}
    # Quando succede cosa (secondi dall'inizio): dice in quale fase si accumula il tempo.
    timeline: list[tuple[float, str]] = []
    run_id = None
    stopped = False
    try:
        for name, data in api.stream(f"/teams/{team['id']}/runs", {"request": case["request"]}):
            now = time.monotonic() - started
            label = {"phase": lambda: f"fase {data.get('phase')}",
                     "task_start": lambda: f"inizio {data.get('agent')}",
                     "task_done": lambda: f"fine {data.get('agent') or data.get('task_id', '')[:8]}",
                     "review": lambda: "revisione", "verification": lambda: "verifica",
                     "done": lambda: "fine run"}.get(name)
            if name == "task_event" and data.get("event") == "notice":
                label = lambda: str((data.get("data") or {}).get("text", ""))[:80]  # noqa: E731
            if name == "task_event" and data.get("event") == "escalate":
                inner = data.get("data") or {}
                label = lambda: (f"sale da {inner.get('from')} a {inner.get('to_label')}: "  # noqa: E731
                                 f"{str(inner.get('reason', ''))[:80]}")
            if name == "summary_token" and "summary_token" not in marks:
                marks["summary_token"] = now
                label = lambda: "primo token della sintesi"  # noqa: E731
            if label:
                timeline.append((round(now, 1), label()))
            if name == "run":
                run_id = data["run_id"]
            elif name == "phase":
                marks.setdefault(f"phase_{data['phase']}", now)
            elif name == "plan":
                marks["plan"] = now
            elif name == "consent_request" and run_id:
                api.call("POST", f"/teams/{team['id']}/runs/{run_id}/consent",
                         {"allow": mode == "ibrido"})
            elif name == "budget_request" and run_id:
                api.call("POST", f"/teams/{team['id']}/runs/{run_id}/budget",
                         {"key": data.get("key", "run"), "allow": False})
                record["budget_hit"] = data.get("key", "run")
            elif name == "error":
                record["error"] = data.get("message", str(data))
            if now > CASE_TIMEOUT_S and run_id and not stopped:
                api.call("POST", f"/teams/{team['id']}/runs/{run_id}/stop")
                stopped = True
                record["timeout"] = True
    except Exception as exc:  # noqa: BLE001 — il caso si registra comunque
        record["error"] = f"{type(exc).__name__}: {exc}"
    record["wall_s"] = round(time.monotonic() - started, 1)
    record["timeline"] = timeline
    record["planning_s"] = round(marks["plan"] - marks.get("phase_planning", 0), 1) if "plan" in marks else None
    if run_id is None:
        return record
    run = api.call("GET", f"/teams/{team['id']}/runs/{run_id}")
    tasks = run["tasks"]
    stats = [t.get("stats") or {} for t in tasks]
    num = lambda key: sum(int(s.get(key) or 0) for s in stats)  # noqa: E731
    record.update({
        "status": run["status"],
        "summary_head": (run.get("summary") or "").splitlines()[0][:80] if run.get("summary") else "",
        "summary": (run.get("summary") or "")[:1200],
        "tasks": len(tasks),
        "rounds": max((t.get("round") or 0 for t in tasks), default=0),
        "agents": sorted({t["agent_name"] for t in tasks}),
        "models": sorted({(t.get("model") or "-").removeprefix("@ollama/") for t in tasks}),
        "cloud_tasks": sum(1 for s in stats if s.get("remote")),
        "tokens_in": num("tokens_in"), "tokens_out": num("tokens_out"),
        "local_tokens_in": num("local_tokens_in"), "local_tokens_out": num("local_tokens_out"),
        "tasks_s": round(num("duration_ms") / 1000, 1),
        "load_s": round(num("load_ms") / 1000, 1), "reloads": num("reloads"),
        "cost_usd": round(sum(float(s.get("cost_usd") or 0) for s in stats), 4),
        "plan_notes": (run.get("plan_notes") or "")[:300],
        "per_task": [
            {"agent": t["agent_name"], "model": (t.get("model") or "-").removeprefix("@ollama/"),
             "s": round(int((t.get("stats") or {}).get("duration_ms") or 0) / 1000, 1),
             "in": int((t.get("stats") or {}).get("tokens_in") or 0),
             "out": int((t.get("stats") or {}).get("tokens_out") or 0), "status": t["status"]}
            for t in tasks
        ],
        # Cosa ha detto chi rivede, giro per giro: serve a capire perché si rifà il lavoro.
        "reviews": [
            {"agent": t["agent_name"], "round": t.get("round") or 0,
             "model": (t.get("model") or "-").removeprefix("@ollama/"),
             "output": (t.get("output") or "")[-1500:]}
            for t in tasks if (t.get("section_name") or "").lower().startswith("revisione")
        ],
    })
    # Come farebbe l'utente: applica le modifiche solo se la revisione le approva.
    approved = "da correggere" not in record["summary_head"].lower()
    record["approved"] = approved
    applied = failed = 0
    if approved:
        for proposal in api.call("GET", f"/proposals?workspace_id={workspace['id']}&status_filter=pending"):
            try:
                api.call("POST", f"/proposals/{proposal['id']}/apply")
                applied += 1
            except RuntimeError:
                failed += 1
    record.update({"proposals_applied": applied, "proposals_failed": failed})
    result = verify(root, project)
    record.update({"project_tests_ok": result["project_tests_ok"], "check_ok": result["checks"].get(case["check"], False),
                   "checks": result["checks"], "diff": result["diff"],
                   "tests_output": result["tests_output"], "check_error": result["checks_failed"].get(int(case["check"]), "")})
    record["passed"] = bool(record["check_ok"] and record["project_tests_ok"])
    try:
        api.call("DELETE", f"/teams/{team['id']}")
    except RuntimeError:
        pass
    return record


def summarize(records: list[dict], previous: list[dict] | None, stamp: str) -> str:
    before = {r["id"]: r for r in previous or []}
    lines = [f"# Benchmark {stamp}", "",
             "| Caso | Esito | Totale | Piano | Compiti | Giri | Token letti | Token scritti | Costo | Modelli |",
             "|---|---|---|---|---|---|---|---|---|---|"]

    def fmt(value: float | None, old: float | None, unit: str = "s") -> str:
        if value is None:
            return "-"
        text = f"{value:g}{unit}"
        if old is not None and old:
            text += f" ({(value - old) / old * 100:+.0f}%)"
        return text

    for r in records:
        old = before.get(r["id"], {})
        lines.append(
            f"| {r['id']} ({'cloud' if r.get('privacy') == 'cloud_allowed' else 'locale'}) | {'✔' if r.get('passed') else ('✖ non approvato' if r.get('approved') is False else '✖')} | {fmt(r['wall_s'], old.get('wall_s'))} | "
            f"{fmt(r.get('planning_s'), old.get('planning_s'))} | {r.get('tasks', '-')} | {r.get('rounds', '-')} | "
            f"{fmt(r.get('tokens_in', 0) + r.get('local_tokens_in', 0) or None, (old.get('tokens_in', 0) + old.get('local_tokens_in', 0)) or None, '')} | "
            f"{(r.get('tokens_out', 0) + r.get('local_tokens_out', 0)) or '-'} | {r.get('cost_usd', 0):g} $ | "
            f"{', '.join(r.get('models', []))} |"
        )
    done = [r for r in records if "wall_s" in r]
    if done:
        passed = sum(1 for r in done if r.get("passed"))
        lines += ["", f"**{passed}/{len(done)} richieste risolte** · tempo totale "
                  f"{sum(r['wall_s'] for r in done) / 60:.1f} min · costo {sum(r.get('cost_usd', 0) for r in done):.4f} $"]
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--root", type=Path, default=DEFAULT_ROOT)
    parser.add_argument("--url", default="http://127.0.0.1:8010")
    parser.add_argument("--solo", nargs="*", default=[], help="id dei casi o prefissi (react, vue-2…)")
    parser.add_argument("--modo", choices=["locale", "ibrido"], default="locale",
                        help="locale: il cloud non si concede; ibrido: si concede (il workspace deve ammetterlo)")
    args = parser.parse_args()
    root: Path = args.root
    cases = json.loads((root / "casi.json").read_text())
    if args.solo:
        cases = [c for c in cases if any(c["id"] == s or c["id"].startswith(s) for s in args.solo)]
    api = Api(args.url)
    if running_now(api):
        print("C'è un lavoro del tavolo in corso: aspetta che finisca.", file=sys.stderr)
        return 2
    workspaces = {w["name"]: w for w in api.call("GET", "/workspaces")}
    out_dir = root / "benchmark" / "risultati"
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    previous = sorted(out_dir.glob("*.json"))
    prior = json.loads(previous[-1].read_text())["records"] if previous else None
    records: list[dict] = []
    for index, case in enumerate(cases, 1):
        workspace = workspaces.get(case["project"])
        if workspace is None:
            print(f"Workspace {case['project']} non trovato", file=sys.stderr)
            return 1
        if args.modo == "ibrido" and workspace["privacy_policy"] == "local_only":
            print(f"{case['project']}: è solo locale, la modalità ibrida non può usare il cloud.", file=sys.stderr)
            return 1
        print(f"[{index}/{len(cases)}] {case['id']} …", flush=True)
        record = run_case(api, root, case, workspace, args.modo)
        records.append(record)
        print(f"    {'✔' if record.get('passed') else '✖'} {record['wall_s']} s · piano {record.get('planning_s')} s"
              f" · {record.get('tokens_in', 0) + record.get('local_tokens_in', 0)} token letti", flush=True)
        (out_dir / f"{stamp}.json").write_text(json.dumps({"stamp": stamp, "mode": args.modo, "records": records}, indent=1, ensure_ascii=False))
        restore(root, case["project"])
    report = summarize(records, prior, stamp)
    (root / "benchmark" / "riepilogo.md").write_text(report)
    print("\n" + report)
    return 0


if __name__ == "__main__":
    sys.exit(main())
