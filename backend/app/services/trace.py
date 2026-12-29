"""Traccia di una richiesta, da capo a fondo (roadmap: osservabilità).

Una richiesta ha un `request_id` (chat: uno per messaggio inviato; tavolo: quello del lavoro,
condiviso da tutti gli agenti). Lo portano i messaggi (richiesta, passi del modello, risultati
degli strumenti) e il registro delle azioni; da lì si ricavano conversazioni, compiti del tavolo e
lavori in background nati dalla richiesta (memoria della risposta, estrazione dei ricordi).

La traccia mette tutto in una timeline con modello, token, tempi, costo ed esito di ogni passo.
Non contiene i testi dei messaggi né i risultati degli strumenti (solo la richiesta, accorciata):
gli argomenti degli strumenti sono quelli già oscurati del registro.
"""

from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import (
    AuditEvent,
    CommandRun,
    Conversation,
    Job,
    Message,
    TeamRun,
    TeamTask,
)

REQUEST_PREVIEW = 200
MIN_WAIT_MS = 500
WAIT_LABEL = {
    "gpu": "in coda per la GPU",
    "consent": "attesa del sì al cloud",
    "budget": "attesa della risposta sul budget",
    "approval": "attesa della conferma di un comando",
}
JOB_WINDOW = timedelta(hours=2)


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def _iso(value: datetime | None) -> str | None:
    return _aware(value).isoformat() if value else None


async def wait_events(
    session: AsyncSession, run: TeamRun | None, conversation_ids: set[Any], tasks: dict[Any, Any]
) -> list[dict[str, Any]]:
    """Il tempo passato ad aspettare: la GPU occupata da un altro agente, o una risposta
    dell'utente (cloud, budget, conferma di un comando)."""
    waits = list((run.state or {}).get("waits") or []) if run is not None else []
    commands = await session.scalars(
        select(CommandRun).where(
            CommandRun.conversation_id.in_(conversation_ids), CommandRun.decided_at.is_not(None)
        )
    )
    for c in commands:
        assert c.decided_at is not None
        ms = int((_aware(c.decided_at) - _aware(c.created_at)).total_seconds() * 1000)
        task = tasks.get(c.conversation_id)
        if ms >= MIN_WAIT_MS:  # sotto: era tra quelli che partono da soli
            waits.append({"kind": "approval", "who": task.agent_name if task else "chat",
                          "at": _iso(c.created_at), "ms": ms})  # fmt: skip
    return [
        {"at": w["at"], "who": w["who"], "kind": "wait", "label": WAIT_LABEL[w["kind"]],
         "wait": w["kind"], "duration_ms": w["ms"]}
        for w in waits
    ]  # fmt: skip


def context_summary(context: dict[str, Any]) -> dict[str, Any]:
    """Fonti del contesto per la traccia: per sezione l'esito, per fonte gli identificativi."""
    return {
        "sections": [
            {"name": s.get("name"), "status": s.get("status"), "chars": s.get("chars")}
            for s in context.get("sections") or []
        ],
        "sources": {
            "facts": [f.get("id") for f in context.get("facts") or []],
            "files": [f"{f.get('path')}:{f.get('start')}-{f.get('end')}"
                      for f in context.get("files") or []],
            "conversations": [c.get("title") for c in context.get("conversations") or []],
            "tasks": [t.get("title") for t in context.get("tasks") or []],
            "previous": [p.get("agent") for p in context.get("previous") or []],
            "documents": list(context.get("documents") or []),
        },
    }  # fmt: skip


async def build_trace(session: AsyncSession, request_id: str) -> dict[str, Any] | None:
    messages = list(
        await session.scalars(
            select(Message).where(Message.request_id == request_id).order_by(Message.created_at)
        )
    )
    audits = list(
        await session.scalars(
            select(AuditEvent).where(AuditEvent.request_id == request_id).order_by(AuditEvent.at)
        )
    )
    if not messages and not audits:
        return None
    conversation_ids = {m.conversation_id for m in messages}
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
    run = None
    if tasks:
        run = await session.get(TeamRun, next(iter(tasks.values())).run_id)

    events: list[dict[str, Any]] = []
    totals = {"tokens_in": 0, "tokens_out": 0, "cost_usd": 0.0, "model_ms": 0, "steps": 0,
              "tools": 0, "errors": 0}  # fmt: skip
    models: dict[str, int] = {}
    request_text = ""
    for m in messages:
        task = tasks.get(m.conversation_id)
        who = task.agent_name if task else "chat"
        base = {"at": _iso(m.created_at), "who": who, "conversation_id": str(m.conversation_id)}
        if m.role == "user":
            if not request_text and not task:
                request_text = m.content[:REQUEST_PREVIEW]
            events.append({**base, "kind": "request" if not task else "task_prompt",
                           "label": "richiesta" if not task else f"compito di {who}"})  # fmt: skip
        elif m.role == "assistant":
            calls = [c.get("name", "") for c in (m.tool_calls or [])]
            totals["steps"] += 1
            totals["tokens_in"] += m.tokens_in or 0
            totals["tokens_out"] += m.tokens_out or 0
            totals["cost_usd"] += m.cost_usd or 0
            totals["model_ms"] += m.duration_ms or 0
            if m.model:
                models[m.model] = models.get(m.model, 0) + 1
            if (context := (m.meta or {}).get("context")) is not None:
                # Da dove viene il contesto di questa risposta: sezioni e fonti (id, percorsi,
                # titoli), mai i testi.
                events.append({**base, "kind": "context", "label": "contesto",
                               **context_summary(context)})  # fmt: skip
            events.append({
                **base, "kind": "model", "label": m.model or "modello",
                "tokens_in": m.tokens_in, "tokens_out": m.tokens_out,
                "duration_ms": m.duration_ms, "load_ms": m.load_ms, "cost_usd": m.cost_usd,
                "gpu": m.gpu, "tools": calls, "answer_chars": len(m.content or ""),
            })  # fmt: skip
    for a in audits:
        if a.kind == "tool":
            totals["tools"] += 1
        if a.outcome in ("error", "blocked", "timeout"):
            totals["errors"] += 1
        events.append({
            "at": _iso(a.at), "who": a.actor or "—", "kind": f"audit:{a.kind}",
            "label": a.name, "outcome": a.outcome, "detail": a.detail, "args": a.args,
            "specialist": a.specialist, "skills": a.skills,
        })  # fmt: skip

    # Lavori in background nati dalla richiesta: memoria della risposta e ricordi.
    message_ids = {str(m.id) for m in messages}
    conversations_s = {str(c) for c in conversation_ids}
    if messages:
        start = messages[0].created_at
        jobs = await session.scalars(
            select(Job).where(
                Job.kind.in_(("index_turn", "extract_memory")),
                Job.created_at >= start - timedelta(seconds=5),
                Job.created_at <= start + JOB_WINDOW,
            )
        )
        for j in jobs:
            payload = j.payload or {}
            if payload.get("message_id") in message_ids or (
                payload.get("conversation_id") in conversations_s
            ):
                events.append({
                    "at": _iso(j.created_at), "who": "coda", "kind": "job", "label": j.kind,
                    "outcome": j.status, "attempts": j.attempts,
                    "started": _iso(j.started_at), "finished": _iso(j.finished_at),
                    "detail": j.last_error,
                })  # fmt: skip

    if run is not None:
        request_text = run.request[:REQUEST_PREVIEW]
        for t in tasks.values():
            if t.status == "error":
                totals["errors"] += 1
    waits = await wait_events(session, run, conversation_ids, tasks)
    events.extend(waits)
    # Agenti in parallelo: le attese si sommano, il totale può superare la durata.
    totals["wait_gpu_ms"] = sum(w["duration_ms"] for w in waits if w["wait"] == "gpu")
    totals["wait_user_ms"] = sum(w["duration_ms"] for w in waits if w["wait"] != "gpu")
    events.sort(key=lambda e: e["at"] or "")
    times = [datetime.fromisoformat(e["at"]) for e in events if e["at"]]
    totals["cost_usd"] = round(totals["cost_usd"], 6)
    return {
        "request_id": request_id,
        "request": request_text,
        "kind": "team" if run is not None else "chat",
        "team_run": (
            {
                "id": str(run.id),
                "team_id": str(run.team_id),
                "status": run.status,
                "tasks": [
                    {"agent": t.agent_name, "status": t.status, "model": t.model}
                    for t in sorted(tasks.values(), key=lambda t: t.position)
                ],
            }
            if run is not None
            else None
        ),  # fmt: skip
        "conversations": [
            {"id": str(c.id), "title": c.title, "kind": c.kind} for c in conversations.values()
        ],
        "started": _iso(min(times)) if times else None,
        "ended": _iso(max(times)) if times else None,
        "elapsed_ms": int((max(times) - min(times)).total_seconds() * 1000) if times else 0,
        "totals": totals,
        "models": models,
        "events": events,
    }


async def recent_traces(session: AsyncSession, limit: int = 30) -> list[dict[str, Any]]:
    """Le ultime richieste con una traccia, con l'anteprima della domanda."""
    rows = (
        await session.execute(
            select(Message.request_id, func.min(Message.created_at).label("at"))
            .where(Message.request_id != "")
            .group_by(Message.request_id)
            .order_by(func.min(Message.created_at).desc())
            .limit(limit)
        )
    ).all()
    out = []
    for request_id, at in rows:
        first = await session.scalar(
            select(Message)
            .where(Message.request_id == request_id, Message.role == "user")
            .order_by(Message.created_at)
            .limit(1)
        )
        task = (
            await session.scalar(
                select(TeamTask).where(TeamTask.conversation_id == first.conversation_id)
            )
            if first is not None
            else None
        )
        run = await session.get(TeamRun, task.run_id) if task is not None else None
        preview = run.request if run is not None else (first.content if first else "")
        out.append({
            "request_id": request_id, "at": _iso(at), "kind": "team" if run else "chat",
            "request": preview[:120],
        })  # fmt: skip
    return out
