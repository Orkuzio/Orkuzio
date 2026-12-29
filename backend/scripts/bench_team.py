"""Benchmark del tavolo di lavoro con un modello locale vero (roadmap: valutazioni multi-agente).

Il tavolo predefinito (coordinatore e sette agenti, tutti sullo stesso modello locale) riceve la
richiesta di correggere il bug voluto di examples/energy-demo (l'IVA sottratta invece che
aggiunta). Ogni tentativo usa una copia del progetto e un database SQLite in memoria: niente tocca
l'app né il suo database. Alla fine le modifiche proposte si applicano in ordine sulla copia e la
correzione si verifica eseguendo il servizio con Node (come in bench_specialists).

Misure per tentativo: correzione riuscita, tempo, compiti pianificati e riusciti, agenti scelti
dal coordinatore, giri di revisione, ripianificazione, token, proposte applicate e in conflitto.

I comandi che chiedono conferma non vengono approvati (nessuno davanti allo schermo); quelli
della lista ammessa girano nella sandbox.

Uso (dalla cartella backend):
    .venv/bin/python -m scripts.bench_team                    # qwen3:8b, 3 tentativi
    .venv/bin/python -m scripts.bench_team --runs 5 --model qwen3:8b
Il risultato va in docs/BENCHMARK_TEAM.md.
"""

import argparse
import asyncio
import json
import shutil
import tempfile
import time
import uuid
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from sqlalchemy import event, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.agents.specialists import load_registry, seed_specialists
from app.config import get_settings
from app.db.models import AppSetting, Base, EditProposal, Provider, TeamRun, TeamTask, Workspace
from app.llm.ollama import OllamaProvider
from app.llm.registry import ModelRegistry
from app.services.proposals import ProposalConflict, apply_proposal
from app.services.team import default_team
from app.services.team.runner import run_team
from scripts.bench_specialists import DEMO, verify

OUTPUT = Path(__file__).resolve().parents[2] / "docs" / "BENCHMARK_TEAM.md"
REQUEST = (
    "Il test «aggiunge l'IVA al totale» del modulo Budget fallisce: il totale non torna. "
    "Trova la causa, correggila con una modifica al codice e fai controllare la correzione."
)


@dataclass
class Attempt:
    ok: bool = False
    reason: str = ""
    seconds: float = 0.0
    planned: list[str] = field(default_factory=list)
    tasks_done: int = 0
    tasks_total: int = 0
    reviews: list[bool] = field(default_factory=list)
    replanned: bool = False
    budget: bool = False
    tokens: int = 0
    proposals: int = 0
    applied: int = 0
    conflicts: int = 0
    verification: str = ""  # verified | approved | contradicted | rejected | (nessuna revisione)
    handoffs: int = 0  # compiti con la consegna strutturata
    error: str = ""


async def _database() -> async_sessionmaker[AsyncSession]:
    engine = create_async_engine(
        "sqlite+aiosqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )

    @event.listens_for(engine.sync_engine, "connect")
    def _foreign_keys(dbapi_connection, _record) -> None:  # noqa: ANN001
        dbapi_connection.execute("PRAGMA foreign_keys=ON")

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    return async_sessionmaker(engine, expire_on_commit=False)


async def attempt(model: str) -> Attempt:
    result = Attempt()
    settings = get_settings()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "energy-demo"
        shutil.copytree(DEMO, root)
        sessionmaker = await _database()
        registry = ModelRegistry()
        ollama = OllamaProvider(settings.ollama_url)
        models = await ollama.list_models()
        await ollama.aclose()
        async with sessionmaker() as session:
            session.add(Provider(
                slug="ollama", name="Ollama", kind="ollama", base_url=settings.ollama_url,
                remote=False,
                models=[{"id": m.name, "capabilities": m.capabilities, "remote": m.remote}
                        for m in models],
            ))  # fmt: skip
            session.add(AppSetting(key="providers_seeded", value=True))
            # Ricordi solo «da rivedere»: il benchmark non insegna niente a nessuno.
            session.add(AppSetting(key="memory_settings", value={"review_mode": "confirm"}))
            workspace = Workspace(id=uuid.uuid4(), name="energy-demo", root_path=str(root))
            session.add(workspace)
            await session.flush()
            team = default_team("Benchmark", workspace.id)
            team.coordinator_model = model
            for agent in team.agents:
                agent.model = model
            session.add(team)
            await session.commit()
            await registry.reload(session)
            await seed_specialists(session)
            await load_registry(session)
            team_id, workspace_id = team.id, workspace.id

        start = time.perf_counter()
        run_id = None
        try:
            async for ev in run_team(
                registry, sessionmaker, team_id, REQUEST,
                num_ctx=settings.agent_num_ctx, max_steps=settings.agent_max_steps,
            ):  # fmt: skip
                data = ev.data if isinstance(ev.data, dict) else {}
                if ev.event not in ("task_event", "summary_token") or data.get("event") in (
                    "tool_call",
                    "approval_request",
                    "command_request",
                    "error",
                ):
                    inner = data.get("data") if ev.event == "task_event" else data
                    print(f"  {time.perf_counter() - start:6.0f}s {ev.event} "
                          f"{json.dumps(inner, ensure_ascii=False, default=str)[:160]}",
                          flush=True)  # fmt: skip
                if ev.event == "run":
                    run_id = uuid.UUID(data["run_id"])
                elif ev.event == "plan":
                    result.planned = [t["agent"] for t in data["tasks"]]
                elif ev.event == "review":
                    result.reviews.append(bool(data["ok"]))
                elif ev.event == "replan":
                    result.replanned = True
                elif ev.event == "budget":
                    result.budget = True
                elif ev.event == "error":
                    result.error = str(data.get("message", ""))[:160]
        finally:
            result.seconds = time.perf_counter() - start
            await registry.aclose()

        async with sessionmaker() as session:
            run = await session.get(TeamRun, run_id) if run_id else None
            tasks = list(await session.scalars(select(TeamTask).where(TeamTask.run_id == run_id)))
            result.tasks_total = len(tasks)
            result.tasks_done = sum(t.status == "done" for t in tasks)
            result.handoffs = sum(1 for t in tasks if t.handoff)
            result.verification = str(
                ((run.state or {}).get("verification") or {}).get("status", "") if run else ""
            )
            result.tokens = sum(
                int((t.stats or {}).get("tokens_in") or 0)
                + int((t.stats or {}).get("tokens_out") or 0)
                for t in tasks
            )
            conversations = [t.conversation_id for t in tasks if t.conversation_id]
            proposals = list(
                await session.scalars(
                    select(EditProposal)
                    .where(EditProposal.conversation_id.in_(conversations))
                    .order_by(EditProposal.created_at)
                )
            )
            workspace_row = await session.get(Workspace, workspace_id)
            assert workspace_row is not None
            result.proposals = len(proposals)
            # Le proposte si applicano nell'ordine in cui sono state fatte (come dall'interfaccia).
            for proposal in proposals:
                try:
                    apply_proposal(proposal, workspace_row)
                    result.applied += 1
                except ProposalConflict:
                    result.conflicts += 1
            await session.commit()
            if run is None or run.status != "done":
                result.reason = f"job {run.status if run else 'not started'} {result.error}"
            elif not result.applied:
                result.reason = "no change proposed"
            else:
                result.ok, result.reason = verify(root)
    return result


def render(model: str, attempts: list[Attempt]) -> str:
    n = len(attempts)
    ok = sum(a.ok for a in attempts)
    mean = lambda values: sum(values) / n if n else 0  # noqa: E731
    lines = [
        "# Work table benchmark — energy-demo",
        "",
        f"Run on {date.today().isoformat()} with `backend/scripts/bench_team.py`: default table "
        f"(coordinator and 7 agents), all on local `{model}`, in-memory database, copy of the "
        "project. Proposals are applied in order and the fix is verified by running the service "
        "with Node.",
        "",
        f"Request (in Italian): «{REQUEST}»",
        "",
        "| Measure | Value |",
        "|---|---|",
        f"| Successful fix | **{ok}/{n}** |",
        f"| Average time | {mean([a.seconds for a in attempts]):.0f} s |",
        f"| Tasks per job (succeeded/total) | {mean([a.tasks_done for a in attempts]):.1f}/"
        f"{mean([a.tasks_total for a in attempts]):.1f} |",
        f"| Tokens per job | {mean([a.tokens for a in attempts]):,.0f} |",
        f"| Reviews (OK/total) | {sum(sum(a.reviews) for a in attempts)}/"
        f"{sum(len(a.reviews) for a in attempts)} |",
        f"| Replanned jobs | {sum(a.replanned for a in attempts)}/{n} |",
        f"| Reviews verified with evidence | "
        f"{sum(a.verification == 'verified' for a in attempts)}/{n} |",
        f"| Tasks with a structured handoff | {sum(a.handoffs for a in attempts)}/"
        f"{sum(a.tasks_total for a in attempts)} |",
        f"| Proposals applied/in conflict | {sum(a.applied for a in attempts)}/"
        f"{sum(a.conflicts for a in attempts)} |",
        "",
        "## Attempts",
        "",
    ]
    for i, a in enumerate(attempts, 1):
        lines.append(
            f"- #{i} {'✅' if a.ok else '❌'} {a.reason} · {a.seconds:.0f} s · plan: "
            f"{', '.join(a.planned) or '—'} · tasks {a.tasks_done}/{a.tasks_total} · "
            f"reviews {['OK' if r else 'to fix' for r in a.reviews] or '—'} · "
            f"{a.tokens} tokens · proposals {a.applied} applied, {a.conflicts} in conflict"
            + f" · verification {a.verification or '—'} · handoffs {a.handoffs}"
            + (" · replanned" if a.replanned else "")
            + (" · budget exhausted" if a.budget else "")
        )
    lines += [
        "",
        "Few attempts: a difference of one is not significant. Times include loading the model and "
        "the coordinator's summary.",
        "",
    ]
    return "\n".join(lines)


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", default="qwen3:8b")
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--no-write", action="store_true")
    args = parser.parse_args()
    # Nessuno davanti allo schermo: un comando che chiede conferma non aspetta 10 minuti, viene
    # considerato non approvato (come in una routine). I comandi ammessi girano nella sandbox.
    from app.tools import commands

    commands.APPROVAL_TIMEOUT_S = 0.5
    attempts = []
    for i in range(1, args.runs + 1):
        a = await attempt(args.model)
        attempts.append(a)
        print(
            f"{'ok ' if a.ok else 'NO '}#{i}: {a.reason} · {a.seconds:.0f}s · piano "
            f"{a.planned} · revisioni {a.reviews} · proposte {a.applied}/{a.proposals}",
            flush=True,
        )
    report = render(args.model, attempts)
    print(report)
    if not args.no_write:
        OUTPUT.write_text(report)
    print(json.dumps({"ok": sum(a.ok for a in attempts), "runs": len(attempts)}))


if __name__ == "__main__":
    asyncio.run(main())
