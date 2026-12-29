"""Consiglio sui modelli a fine lavoro: i fatti dal database, poi `orchestration.advice`.

Si applica con un comando (`apply`) o a mano nelle impostazioni; nulla cambia da solo.
"""

import uuid
from collections.abc import Callable
from dataclasses import replace
from datetime import timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.auto import (
    CAP_NEEDED,
    cloud_needs_cap,
    load_ladder,
    load_options,
    save_ladder,
    save_options,
)
from app.db.models import (
    Conversation,
    EditProposal,
    Message,
    Team,
    TeamAgent,
    TeamRun,
    TeamTask,
    Workspace,
    utcnow,
)
from app.llm.base import ModelInfo
from app.orchestration.advice import (
    EDIT_TOOLS,
    Advice,
    ModelUse,
    RunFacts,
    TaskFacts,
    advise,
    warning_signs,
)
from app.orchestration.handoff import parse_handoff

HISTORY_DAYS = 30
NUDGE_PREFIX = "Non hai chiamato propose_edit"


def model_uses(messages: list[Message]) -> list[ModelUse]:
    """Per ogni modello che ha lavorato nella conversazione, strumenti e modifiche (con gli
    errori), nell'ordine in cui sono comparsi. Un risultato è del modello che l'ha chiesto."""
    uses: dict[str, ModelUse] = {}
    current: ModelUse | None = None
    for m in messages:
        if m.role == "assistant" and m.model:
            current = uses.setdefault(m.model, ModelUse(m.model))
        elif m.role == "tool" and current is not None:
            failed = m.content.startswith("ERRORE:")
            current.tool_calls += 1
            current.tool_errors += failed
            if m.tool_name in EDIT_TOOLS:
                current.edit_calls += 1
                current.edit_errors += failed
    return list(uses.values())


async def _messages(session: AsyncSession, ids: list[uuid.UUID]) -> dict[uuid.UUID, list[Message]]:
    out: dict[uuid.UUID, list[Message]] = {}
    if not ids:
        return out
    for m in await session.scalars(
        select(Message).where(Message.conversation_id.in_(ids)).order_by(Message.created_at)
    ):
        out.setdefault(m.conversation_id, []).append(m)
    return out


async def _history(session: AsyncSession, exclude: set[uuid.UUID]) -> dict[str, tuple[int, int]]:
    """Modifiche tentate e fallite per modello negli altri lavori del tavolo, ultimi giorni."""
    since = utcnow() - timedelta(days=HISTORY_DAYS)
    ids = [
        c for c in await session.scalars(
            select(Conversation.id).where(Conversation.kind == "team",
                                          Conversation.created_at >= since)
        ) if c not in exclude
    ]  # fmt: skip
    totals: dict[str, list[int]] = {}
    for messages in (await _messages(session, ids)).values():
        for use in model_uses(messages):
            entry = totals.setdefault(use.model, [0, 0])
            entry[0] += use.edit_calls
            entry[1] += use.edit_errors
    return {model: (calls, errors) for model, (calls, errors) in totals.items()}


async def gather(
    session: AsyncSession,
    run_id: uuid.UUID,
    models: list[ModelInfo],
    normalize: Callable[[str], str] = lambda ref: ref,
) -> RunFacts | None:
    """`normalize`: la scala salvata può avere nomi brevi («qwen3:8b»), i messaggi no."""
    run = await session.get(TeamRun, run_id)
    if run is None:
        return None
    team = await session.get(Team, run.team_id)
    if team is None:
        return None
    workspace = await session.get(Workspace, team.workspace_id) if team.workspace_id else None
    agents = {a.id: a for a in await session.scalars(
        select(TeamAgent).where(TeamAgent.team_id == team.id)
    )}  # fmt: skip
    rows = list(await session.scalars(
        select(TeamTask).where(TeamTask.run_id == run_id).order_by(TeamTask.position)
    ))  # fmt: skip
    conversations = [t.conversation_id for t in rows if t.conversation_id]
    by_conversation = await _messages(session, conversations)
    proposals: dict[uuid.UUID, int] = {}
    if conversations:
        for p in await session.scalars(
            select(EditProposal).where(EditProposal.conversation_id.in_(conversations))
        ):
            if p.conversation_id is not None:
                proposals[p.conversation_id] = proposals.get(p.conversation_id, 0) + 1
    tasks = []
    for row in rows:
        agent = agents.get(row.agent_id) if row.agent_id else None
        if agent is None:
            continue
        messages = by_conversation.get(row.conversation_id, []) if row.conversation_id else []
        stats = row.stats or {}
        review = (row.verification or {}).get("review")
        tasks.append(TaskFacts(
            agent_id=str(agent.id), agent=agent.name, agent_model=agent.model,
            auto_start=agent.auto_start, edits=agent.can_edit or _profile_edits(agent),
            status=row.status, models=model_uses(messages),
            proposals=proposals.get(row.conversation_id, 0) if row.conversation_id else 0,
            claims_files=bool((parse_handoff(row.output or "") or {}).get("files")),
            nudged=any(m.role == "user" and m.content.startswith(NUDGE_PREFIX)
                       for m in messages),
            tokens=int(stats.get("tokens_in") or 0) + int(stats.get("tokens_out") or 0),
            review=review if isinstance(review, dict) else None,
            verification=(row.verification or {}).get("status"),
            error=row.output if row.status == "error" else "",
        ))  # fmt: skip
    state = run.state or {}
    usage = state.get("usage") or {}
    options = await load_options(session)
    return RunFacts(
        tasks=tasks,
        ladder=[
            normalize(name) + ("+think" if think else "")
            for name, _, think in (e.partition("+") for e in await load_ladder(session))
        ],
        available={
            m.name: {"remote": m.remote, "capabilities": list(m.capabilities)}
            for m in models
            if "embedding" not in m.capabilities
        },  # fmt: skip
        review_setting=team.review_model,
        cloud_allowed=workspace is None or workspace.privacy_policy != "local_only",
        consent=state.get("consent"),
        # Cloud senza limite: nessun budget da consigliare.
        cloud_budget=10**12 if options.cloud_unlimited else options.cloud_budget_tokens,
        verification=(state.get("verification") or {}).get("status"),
        tokens=int(usage.get("tokens") or 0),
        token_limit=int((usage.get("limits") or {}).get("tokens") or 0),
        history=await _history(session, set(conversations)),
    )


def _profile_edits(agent: TeamAgent) -> bool:
    from app.agents.profiles import profile_of

    return profile_of(agent.profile).edit


async def compute(
    session: AsyncSession,
    run_id: uuid.UUID,
    models: list[ModelInfo],
    normalize: Callable[[str], str] = lambda ref: ref,
) -> dict[str, Any] | None:
    """I segnali del lavoro e i consigli, da salvare nello stato del lavoro (None: lavoro ok)."""
    facts = await gather(session, run_id, models, normalize)
    if facts is None:
        return None
    signs = warning_signs(facts)
    items = advise(facts)
    if not items:
        return None
    return {"signs": signs, "items": [a.as_dict() for a in items]}


class AdviceError(ValueError):
    pass


async def apply(session: AsyncSession, run: TeamRun, advice_id: str) -> dict[str, Any]:
    """Applica un consiglio del lavoro e lo segna come applicato."""
    state = dict(run.state or {})
    advice = dict(state.get("advice") or {})
    items = [dict(i) for i in advice.get("items") or []]
    item = next((i for i in items if i["id"] == advice_id), None)
    if item is None:
        raise AdviceError("Consiglio non trovato")
    if item.get("applied"):
        return advice
    change: dict[str, Any] = item["change"]
    kind = item["kind"]
    if kind == "agent_start":
        agent = await session.get(TeamAgent, uuid.UUID(change["agent_id"]))
        if agent is None or agent.team_id != run.team_id:
            raise AdviceError("L'agente non c'è più")
        agent.model, agent.auto_start = "auto", change["auto_start"]
    elif kind in ("ladder_remove", "ladder_add"):
        ladder = await load_ladder(session)
        model = change["model"]
        short = model.split("/", 1)[-1]
        if kind == "ladder_remove":
            # La scala può avere il nome breve («qwen3:8b») o completo («@ollama/qwen3:8b»).
            ladder = [e for e in ladder if e.split("+", 1)[0] not in (model, short)] or ladder
        elif model not in ladder and short not in ladder:
            position = min(int(change.get("position", len(ladder))), len(ladder))
            ladder = [*ladder[:position], model, *ladder[position:]]
        await save_ladder(session, ladder)
    elif kind == "review_model":
        team = await session.get(Team, run.team_id)
        if team is None:
            raise AdviceError("Il tavolo non c'è più")
        team.review_model = change["review_model"]
    elif kind == "cloud_budget":
        options = await load_options(session)
        budget = int(change["cloud_budget_tokens"])
        wanted = replace(options, cloud_budget_tokens=budget)
        if cloud_needs_cap(wanted, options):
            raise AdviceError(CAP_NEEDED)
        await save_options(session, wanted)
    else:
        raise AdviceError(f"Consiglio sconosciuto: {kind}")
    item["applied"] = True
    advice["items"] = items
    run.state = {**state, "advice": advice}
    await session.commit()
    return advice


__all__ = ["Advice", "AdviceError", "apply", "compute", "gather", "model_uses"]
