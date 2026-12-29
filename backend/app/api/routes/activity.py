"""Attività: in un punto solo quello che è in corso, da approvare, appena fatto o in arrivo.

Lavori del tavolo (con la fase se sono in esecuzione), modifiche da approvare e applicate di
recente (annullabili), azioni esterne con esito incerto (da riconciliare), coda dei lavori in
background e prossime routine. Le azioni restano negli endpoint di ciascuna parte; qui solo la
riconciliazione delle azioni esterne.
"""

import uuid
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy import func, select

from app.api.deps import SessionDep
from app.api.schemas import ProposalOut
from app.db.models import (
    Conversation,
    EditProposal,
    Routine,
    Team,
    TeamRun,
    TeamTask,
    Workspace,
)
from app.services import tool_calls
from app.services.jobs import get_jobs

router = APIRouter(tags=["activity"])

RECENT_RUNS = 10
RECENT_APPLIED = 15
PENDING_LIMIT = 50


async def _sources(
    session: SessionDep, proposals: list[EditProposal]
) -> dict[uuid.UUID, dict[str, Any]]:
    """Da dove viene ogni proposta: una chat (titolo) o un lavoro del tavolo (team e lavoro)."""
    conversation_ids = {p.conversation_id for p in proposals if p.conversation_id}
    if not conversation_ids:
        return {}
    conversations = {
        c.id: c
        for c in await session.scalars(
            select(Conversation).where(Conversation.id.in_(conversation_ids))
        )
    }
    tasks = {
        t.conversation_id: t
        for t in await session.scalars(
            select(TeamTask).where(TeamTask.conversation_id.in_(conversation_ids))
        )
    }
    runs = {
        r.id: r
        for r in await session.scalars(
            select(TeamRun).where(TeamRun.id.in_({t.run_id for t in tasks.values()}))
        )
    }
    out: dict[uuid.UUID, dict[str, Any]] = {}
    for cid in conversation_ids:
        task = tasks.get(cid)
        if task is not None and task.run_id in runs:
            run = runs[task.run_id]
            out[cid] = {
                "kind": "team", "team_id": str(run.team_id), "run_id": str(run.id),
                "title": f"{task.agent_name}: {run.request[:80]}",
            }  # fmt: skip
        elif cid in conversations:
            out[cid] = {"kind": "chat", "conversation_id": str(cid),
                        "title": conversations[cid].title}  # fmt: skip
    return out


async def _proposals(session: SessionDep, query: Any) -> list[dict[str, Any]]:
    rows = list(await session.scalars(query))
    sources = await _sources(session, rows)
    names = {
        w.id: w.name
        for w in await session.scalars(
            select(Workspace).where(Workspace.id.in_({p.workspace_id for p in rows}))
        )
    }
    return [
        {
            **ProposalOut.model_validate(p).model_dump(mode="json"),
            "workspace_name": names.get(p.workspace_id, ""),
            "source": sources.get(p.conversation_id) if p.conversation_id else None,
        }
        for p in rows
    ]


@router.get("/activity")
async def activity(session: SessionDep, request: Request) -> dict[str, Any]:
    manager = getattr(request.app.state, "team_runs", None)
    running = list(
        await session.scalars(
            select(TeamRun).where(TeamRun.status == "running").order_by(TeamRun.created_at.desc())
        )
    )
    recent = list(
        await session.scalars(
            select(TeamRun)
            .where(TeamRun.status != "running")
            .order_by(TeamRun.created_at.desc())
            .limit(RECENT_RUNS)
        )
    )
    runs = running + recent
    teams = {
        t.id: t.name
        for t in await session.scalars(select(Team).where(Team.id.in_({r.team_id for r in runs})))
    }
    progress = dict(
        (
            await session.execute(
                select(TeamTask.run_id, func.count())
                .where(
                    TeamTask.run_id.in_([r.id for r in runs]),
                    TeamTask.status.in_(("done", "error")),
                )
                .group_by(TeamTask.run_id)
            )
        ).all()
    )
    totals = dict(
        (
            await session.execute(
                select(TeamTask.run_id, func.count())
                .where(TeamTask.run_id.in_([r.id for r in runs]))
                .group_by(TeamTask.run_id)
            )
        ).all()
    )
    team_runs = []
    for r in runs:
        live = manager.status(r.id) if manager is not None else None
        team_runs.append({
            "id": str(r.id), "team_id": str(r.team_id), "team": teams.get(r.team_id, ""),
            "request": r.request[:200], "status": r.status, "error": r.error,
            # Routine al tavolo interrotta dalla coda: nessuno la esegue finché la coda non la
            # riprende (non «in corso»).
            "phase": live["phase"] if live else (
                "queued" if r.status == "running" and (r.state or {}).get("routine") else None
            ),
            "tasks_done": int(progress.get(r.id, 0)), "tasks_total": int(totals.get(r.id, 0)),
            "created_at": r.created_at.isoformat(),
        })  # fmt: skip

    pending = await _proposals(
        session,
        select(EditProposal)
        .where(EditProposal.status == "pending")
        .order_by(EditProposal.created_at.desc())
        .limit(PENDING_LIMIT),
    )
    # Le più recenti, ma mostrate nell'ordine in cui vanno applicate.
    pending.reverse()
    applied = await _proposals(
        session,
        select(EditProposal)
        .where(EditProposal.status == "applied")
        .order_by(EditProposal.decided_at.desc())
        .limit(RECENT_APPLIED),
    )
    routines = [
        {
            "id": str(r.id),
            "name": r.name,
            "enabled": r.enabled,
            "next_run_at": r.next_run_at.isoformat() if r.next_run_at else None,
            "last_run_at": r.last_run_at.isoformat() if r.last_run_at else None,
            "last_status": r.last_status,
            "last_error": r.last_error,
            "conversation_id": str(r.conversation_id) if r.conversation_id else None,
        }  # fmt: skip
        for r in await session.scalars(
            select(Routine).order_by(Routine.enabled.desc(), Routine.next_run_at)
        )
    ]
    jobs = get_jobs()
    queue = await jobs.summary() if jobs is not None else None
    waiting_consent = sum(1 for t in team_runs if t["phase"] == "consent")
    uncertain = [_receipt(r) for r in await tool_calls.uncertain(session)]
    return {
        "counts": {
            "running": len(running),
            "to_approve": len(pending) + waiting_consent + len(uncertain),
            "failed_jobs": (queue or {}).get("counts", {}).get("failed", 0),
        },
        "team_runs": team_runs,
        "pending_proposals": pending,
        "applied_proposals": applied,
        "uncertain_actions": uncertain,
        "jobs": queue,
        "routines": routines,
    }


def _receipt(row: Any) -> dict[str, Any]:
    return {
        "key": row.key, "tool": row.tool, "args": row.args or {}, "actor": row.actor,
        "request_id": row.request_id, "detail": row.content[:400],
        "conversation_id": str(row.conversation_id) if row.conversation_id else None,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }  # fmt: skip


class Resolution(BaseModel):
    happened: bool


@router.post("/activity/uncertain/{key}")
async def resolve_uncertain(key: str, body: Resolution, session: SessionDep) -> dict[str, Any]:
    """Com'è andata un'azione esterna con esito incerto: avvenuta (non si ripete) o no."""
    row = await tool_calls.resolve(session, key, body.happened)
    if row is None:
        raise HTTPException(404, "Nessuna azione con esito incerto con questa chiave")
    return {"key": key, "happened": body.happened}
