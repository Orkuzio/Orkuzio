"""Consenso al cloud, comandi eseguiti dai colleghi e scelta dei modelli degli agenti."""

import asyncio
import uuid
from collections.abc import Callable
from typing import Any

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.auto import Rung, load_options
from app.agents.profiles import profile_of
from app.db.models import (
    CommandRun,
    EditProposal,
    TeamAgent,
    TeamTask,
    Workspace,
)
from app.llm.base import ModelInfo
from app.sandbox import test_output
from app.sandbox.autocheck import TESTS_REASON
from app.services.auto_history import cloud_tokens_today
from app.services.chat import (
    resolve_ladder,
)
from app.services.team.planning import PlannedTask

# --- consenso al cloud ---------------------------------------------------------------------

CONSENT_TIMEOUT_S = 600
# Esecuzioni in attesa della risposta dell'utente sul cloud: run_id → risposta.
_consents: dict[uuid.UUID, asyncio.Future[bool]] = {}


# Budget esaurito: l'utente può farlo continuare (lavoro, compito o giro di un agente).
# (lavoro, chiave) → risposta. La chiave: «run», «task:<id>» o «execution:<id>».
_budget_requests: dict[tuple[uuid.UUID, str], asyncio.Future[bool]] = {}


def give_budget(run_id: uuid.UUID, key: str, allow: bool) -> bool:
    """Risposta alla richiesta «budget esaurito: continuo?» (False se non c'è attesa)."""
    future = _budget_requests.get((run_id, key))
    if future is None or future.done():
        return False
    future.set_result(allow)
    return True


async def ask_budget(
    run_id: uuid.UUID,
    key: str,
    emit: Callable[[Any], Any],
    data: dict[str, Any],
    wait_s: float | None = None,
) -> bool:
    """Chiede all'utente se continuare oltre il budget; senza risposta entro `wait_s`, no."""
    from app.config import get_settings
    from app.services.team.prompts import _event

    wait_s = get_settings().team_budget_wait_s if wait_s is None else wait_s
    future: asyncio.Future[bool] = asyncio.get_running_loop().create_future()
    _budget_requests[(run_id, key)] = future
    await emit(_event("budget_request", key=key, timeout_s=int(wait_s), **data))
    try:
        allow = await asyncio.wait_for(future, wait_s)
    except TimeoutError:
        allow = False
    finally:
        _budget_requests.pop((run_id, key), None)
    await emit(_event("budget_answer", key=key, allow=allow))
    return allow


def give_consent(run_id: uuid.UUID, allow: bool) -> bool:
    """Risposta dell'utente alla richiesta di usare il cloud (False se non c'è attesa)."""
    future = _consents.get(run_id)
    if future is None or future.done():
        return False
    future.set_result(allow)
    return True


async def commands_of(
    session: AsyncSession, previous: list[TeamTask], *, tail_lines: int = 3
) -> dict[uuid.UUID, list[str]]:
    """Comandi eseguiti nelle conversazioni dei colleghi, con exit code e fine dell'output
    (più lunga per chi rivede: `tail_lines`)."""
    ids = [t.conversation_id for t in previous if t.conversation_id]
    if not ids:
        return {}
    out: dict[uuid.UUID, list[str]] = {}
    rows = await session.scalars(
        select(CommandRun)
        .where(CommandRun.conversation_id.in_(ids))
        .order_by(CommandRun.created_at)
    )
    for c in rows:
        if c.status in ("done", "failed"):
            lines = c.output.strip().splitlines()[-tail_lines:]
            if c.reason == TESTS_REASON and c.exit_code != 0 and tail_lines > 3:
                # Chi rivede deve sapere quale test fallisce, non solo quanti.
                lines = test_output.failures(c.output).splitlines()
            tail = (" ".join(lines)[:240] if tail_lines <= 3
                    else "\n    " + "\n    ".join(lines))[:3000]  # fmt: skip
            result = f"uscita {c.exit_code}" if c.exit_code is not None else "tempo scaduto"
            line = f"- $ {c.command} → {result}" + (f": {tail}" if tail else "")
        else:
            line = f"- $ {c.command} → non eseguito ({c.status})"
        out.setdefault(c.conversation_id, []).append(line)  # type: ignore[arg-type]
    return out


ARTIFACT_CHARS = 3_000
ARTIFACTS_TOTAL_CHARS = 12_000


async def artifacts_of(
    session: AsyncSession, previous: list[TeamTask]
) -> dict[uuid.UUID, list[str]]:
    """Diff e file creati dai colleghi (proposte in sospeso o applicate): li vede chi rivede."""
    ids = [t.conversation_id for t in previous if t.conversation_id]
    if not ids:
        return {}
    out: dict[uuid.UUID, list[str]] = {}
    budget = ARTIFACTS_TOTAL_CHARS
    rows = await session.scalars(
        select(EditProposal)
        .where(
            EditProposal.conversation_id.in_(ids), EditProposal.status.in_(("pending", "applied"))
        )
        .order_by(EditProposal.created_at)
    )
    for p in rows:
        diff = (p.diff or "").strip()
        cap = max(0, min(ARTIFACT_CHARS, budget))
        if len(diff) > cap:
            diff = diff[:cap] + "\n[… diff troncato]"
        budget -= len(diff)
        label = "nuovo file" if p.kind == "create" else "modifica"
        out.setdefault(p.conversation_id, []).append(  # type: ignore[arg-type]
            f"--- {p.path} ({label}, {p.status})\n{diff}"
        )
    return out


async def agent_ladder(
    session: AsyncSession,
    agent: TeamAgent,
    models: list[ModelInfo],
    workspace: Workspace | None,
    normalize: Callable[[str], str],
) -> list[Rung]:
    # Un agente che cerca sul web usa strumenti anche senza workspace.
    needs_tools = workspace is not None or profile_of(agent.profile).web
    return await resolve_ladder(session, normalize(agent.model), models, workspace,
                                normalize=normalize, needs_tools=needs_tools)  # fmt: skip


async def cloud_agents(
    session: AsyncSession,
    planned: list[PlannedTask],
    models: list[ModelInfo],
    workspace: Workspace | None,
    normalize: Callable[[str], str],
) -> list[dict[str, Any]]:
    """Agenti del piano che potrebbero usare un modello remoto (scelto o nella scala Auto)."""
    seen: dict[uuid.UUID, dict[str, Any]] = {}
    for task in planned:
        if task.agent.id in seen:
            continue
        try:
            ladder = await agent_ladder(session, task.agent, models, workspace, normalize)
        except HTTPException:
            continue
        remote = [r.label for r in ladder if r.remote]
        if remote:
            seen[task.agent.id] = {"agent": task.agent.name, "models": remote,
                                   "agent_id": task.agent.id,
                                   "local": any(not r.remote for r in ladder)}  # fmt: skip
    return list(seen.values())


async def cloud_allowed_by_budget(session: AsyncSession, models: list[ModelInfo]) -> bool:
    options = await load_options(session)
    if options.cloud_unlimited:
        return True
    if options.cloud_budget_tokens <= 0:
        return False
    used = await cloud_tokens_today(session, {m.name for m in models if m.remote})
    return used < options.cloud_budget_tokens
