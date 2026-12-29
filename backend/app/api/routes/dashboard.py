"""Dashboard: in una schermata cosa tocca all'utente, come sta il sistema, cosa è successo e
quanto si è speso.

Solo lettura e solo riassunti: `/dashboard/alerts` dà le cose da fare, `/dashboard` il resto.
GPU e modelli in memoria vengono da `/monitor/live`.
"""

from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import APIRouter, Request
from sqlalchemy import select

from app.agents.auto import load_options
from app.api.deps import RegistryDep, SessionDep
from app.api.routes.activity import activity
from app.assistant import alerts
from app.db.models import Fact, Routine, Team, TeamRun, TeamTask
from app.services.auto_history import spent_since, spent_this_month, spent_today
from app.services.chat.prompts import make_title

router = APIRouter(tags=["dashboard"])

PROBLEM_DAYS = 7
MAX_PROBLEMS = 8
MAX_DECISIONS = 12
MAX_HISTORY = 15
MAX_PROJECTS = 6
# Fasi di un lavoro «in corso» che in realtà non avanza.
STUCK_PHASES = ("consent", "queued", None)


def _utc(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def _first_line(text: str, limit: int = 160) -> str:
    """La prima riga con del testo, senza i segni del markdown."""
    for line in text.splitlines():
        clean = line.strip().lstrip("#>-* ").replace("**", "").replace("`", "")
        if clean:
            return clean[:limit]
    return ""


def _run_href(team_id: object, run_id: object) -> str:
    return f"/team?team={team_id}&run={run_id}"


async def _agents(session: SessionDep, runs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Chi sta lavorando adesso: i compiti in esecuzione dei lavori che avanzano."""
    live = {r["id"]: r for r in runs if r["status"] == "running" and r["phase"] not in STUCK_PHASES}
    if not live:
        return []
    tasks = await session.scalars(
        select(TeamTask).where(TeamTask.status == "running").order_by(TeamTask.position)
    )
    out = []
    for task in tasks:
        run = live.get(str(task.run_id))
        if run is None:
            continue
        attempts = task.attempts or []
        model = task.model or (attempts[-1].get("model") if attempts else None)
        out.append({
            "name": task.agent_name, "model": model, "team": run["team"],
            "href": _run_href(run["team_id"], run["id"]),
        })  # fmt: skip
    return out


def _entry(
    kind: str,
    title: str,
    tag: str,
    detail: str,
    at: str | None,
    href: str,
    ok: bool = True,
    full: str = "",
) -> dict[str, Any]:
    """Una riga della cronologia. `title` è breve; `full` (il testo per intero) e `detail`
    (com'è andata) si vedono aprendola. `tag` è il tavolo, a parte per non ripeterlo."""
    return {
        "kind": kind, "title": title, "tag": tag, "detail": detail, "at": at, "href": href,
        "ok": ok, "full": full,
    }  # fmt: skip


def _run_title(run: TeamRun) -> str:
    return (run.state or {}).get("title") or make_title(run.request)


def _outcome(summary: str) -> str:
    """La prima riga della sintesi che dice qualcosa: senza intestazioni e saluti."""
    for line in summary.splitlines():
        clean = _first_line(line, 220)
        if len(clean) > 20 and not line.lstrip().startswith("#"):
            return clean
    return _first_line(summary, 220)


def _reason(run: TeamRun) -> str:
    """Perché un lavoro concluso non è andato bene."""
    evidence = ((run.state or {}).get("verification") or {}).get("evidence") or []
    return "; ".join(str(e) for e in evidence[:2])[:220]


async def _problems(session: SessionDep, data: dict[str, Any]) -> list[dict[str, Any]]:
    """Lavori finiti in errore, routine fallite e lavori in background non riusciti."""
    since = datetime.now(UTC) - timedelta(days=PROBLEM_DAYS)
    rows = await session.execute(
        select(TeamRun, Team.name)
        .join(Team, Team.id == TeamRun.team_id)
        .where(TeamRun.status == "error", TeamRun.created_at >= since)
        .order_by(TeamRun.created_at.desc())
        .limit(MAX_PROBLEMS)
    )
    out = [
        _entry("team", _run_title(run), team, _first_line(run.error or ""),
               _utc(run.created_at).isoformat(), _run_href(run.team_id, run.id), ok=False,
               full=run.request[:600])
        for run, team in rows
    ]  # fmt: skip
    out += [
        _entry("routine", r["name"], "routine", _first_line(r["last_error"] or ""),
               r["last_run_at"], "/routines", ok=False)
        for r in data["routines"]
        if r["last_status"] == "error"
    ]  # fmt: skip
    out += [
        _entry("job", j["kind"], "in background", _first_line(j["last_error"] or ""),
               j["run_after"], "/monitor", ok=False)
        for j in (data["jobs"] or {}).get("jobs", [])
        if j["status"] == "failed"
    ]  # fmt: skip
    return out[:MAX_PROBLEMS]


async def _decisions(session: SessionDep) -> list[dict[str, Any]]:
    """Le ultime cose decise o concluse: decisioni in memoria, lavori del tavolo, routine."""
    out: list[dict[str, Any]] = []
    facts = await session.scalars(
        select(Fact)
        .where(Fact.kind == "decision", Fact.status.in_(("active", "pending")))
        .order_by(Fact.created_at.desc())
        .limit(MAX_DECISIONS)
    )
    for f in facts:
        title = make_title(f.subject or _first_line(f.content, 100))
        out.append(_entry("memory", title, "decisione", "", _utc(f.created_at).isoformat(),
                          "/memory", full=f.content[:600]))  # fmt: skip
    runs = await session.execute(
        select(TeamRun, Team.name)
        .join(Team, Team.id == TeamRun.team_id)
        .where(TeamRun.status == "done")
        .order_by(TeamRun.created_at.desc())
        .limit(MAX_DECISIONS)
    )
    for run, team in runs:
        checked = ((run.state or {}).get("verification") or {}).get("status")
        ok = checked not in ("contradicted", "rejected")
        out.append(_entry("team", _run_title(run), team,
                          _outcome(run.summary) if ok else _reason(run),
                          _utc(run.created_at).isoformat(), _run_href(run.team_id, run.id),
                          ok=ok, full=run.request[:600]))  # fmt: skip
    routines = await session.scalars(
        select(Routine)
        .where(Routine.last_status == "ok", Routine.last_run_at.is_not(None))
        .order_by(Routine.last_run_at.desc())
        .limit(MAX_DECISIONS)
    )
    for r in routines:
        assert r.last_run_at is not None
        href = f"/?c={r.conversation_id}" if r.conversation_id else "/routines"
        out.append(_entry("routine", r.name, "routine", "eseguita",
                          _utc(r.last_run_at).isoformat(), href))  # fmt: skip
    return out


async def _projects(session: SessionDep) -> list[dict[str, Any]]:
    """Un tavolo per progetto: quando si è mosso e quando ha portato a termine un lavoro l'ultima
    volta. Cosa c'è da sistemare lo dice `/dashboard/alerts`, lavoro per lavoro."""
    rows = await session.execute(
        select(TeamRun.team_id, Team.name, TeamRun.status, TeamRun.state, TeamRun.created_at)
        .join(Team, Team.id == TeamRun.team_id)
        .order_by(TeamRun.created_at.desc())
    )
    projects: dict[str, dict[str, Any]] = {}
    for team_id, name, status, state, created_at in rows:
        project = projects.setdefault(str(team_id), {
            "team_id": str(team_id), "name": name, "completed_at": None,
            "last_at": _utc(created_at).isoformat(), "href": f"/team?team={team_id}",
        })  # fmt: skip
        checked = ((state or {}).get("verification") or {}).get("status")
        # Dal più recente: il primo riuscito è l'ultimo completamento.
        if status == "done" and checked not in ("contradicted", "rejected"):
            project["completed_at"] = project["completed_at"] or _utc(created_at).isoformat()
    return list(projects.values())[:MAX_PROJECTS]


def _stuck_runs(runs: list[dict[str, Any]]) -> list[dict[str, str | None]]:
    return [
        {
            "team": r["team"], "request": r["request"], "phase": r["phase"],
            "href": _run_href(r["team_id"], r["id"]),
        }
        for r in runs
        if r["status"] == "running" and r["phase"] in STUCK_PHASES
    ]  # fmt: skip


@router.get("/dashboard")
async def dashboard(session: SessionDep, request: Request) -> dict[str, Any]:
    data = await activity(session, request)
    runs = data["team_runs"]
    queue = data["jobs"] or {}
    counts = queue.get("counts", {})
    options = await load_options(session)
    week_start = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    week_start -= timedelta(days=6)
    history = [*await _problems(session, data), *await _decisions(session)]
    history.sort(key=lambda e: e["at"] or "", reverse=True)
    return {
        "system": {
            "running_runs": len(
                [r for r in runs if r["status"] == "running" and r["phase"] not in STUCK_PHASES]
            ),
            "agents": await _agents(session, runs),
            "queue": {
                "queued": counts.get("queued", 0), "running": counts.get("running", 0),
                "paused": bool(queue.get("paused")),
            },
        },
        "history": history[:MAX_HISTORY],
        "projects": await _projects(session),
        "costs": {
            "today_usd": round(await spent_today(session), 6),
            "week_usd": round(await spent_since(session, week_start), 6),
            "month_usd": round(await spent_this_month(session), 6),
            "monthly_limit_usd": options.monthly_limit_usd,
        },
    }  # fmt: skip


@router.get("/dashboard/alerts")
async def dashboard_alerts(
    session: SessionDep, request: Request, registry: RegistryDep
) -> list[dict[str, Any]]:
    """Le cose da fare: a parte, perché costano più del resto e cambiano di rado."""
    stuck = _stuck_runs((await activity(session, request))["team_runs"])
    return await alerts.build(session, registry.normalize, registry.is_remote, stuck)
