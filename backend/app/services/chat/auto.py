"""Modalità Auto: da quale gradino partire e se serve il consenso al cloud."""

import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.auto import (
    Rung,
    load_options,
)
from app.agents.routing import (
    estimate_tokens,
    fits,
    needed_context,
    route_score,
    rung_key,
    rung_stats,
    start_index,
    sticky_index,
)
from app.llm.base import (
    ChatMessage,
    ModelInfo,
)
from app.services.auto_history import (
    cloud_tokens_today,
    recent_turns,
)

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class AutoChoice:
    ladder: list[Rung]
    remote_ok: bool
    verify: bool


def prefer_model(
    full: list[Rung], chosen: list[Rung], model: str, normalize: Callable[[str], str]
) -> tuple[list[Rung], bool]:
    """Modello preferito dello specialista: in Auto si parte da lì e si sale come al solito.

    Vale solo se il modello è nella scala Auto già filtrata (privacy, capacità, limite di spesa):
    una preferenza non apre mai il cloud a un workspace solo locale. (scala, applicata?)
    """
    if not model or model == "auto":
        return chosen, False
    wanted = normalize(model)
    index = next(
        (i for i, r in enumerate(full) if wanted in (r.model, f"{r.model}+think") or
         normalize(r.model) == wanted),
        None,
    )  # fmt: skip
    if index is None:
        return chosen, False
    return [full[index], *full[index + 1 :]], True


async def choose_auto_start(
    session: AsyncSession,
    ladder: list[Rung],
    history: list[ChatMessage],
    system: str | None,
    tools: list[dict[str, object]] | None,
    request: str,
    conversation_turns: list[Any],
    models: list[ModelInfo],
    *,
    consent: bool | None = None,
) -> AutoChoice:
    """Gradini da provare in Auto, dal primo utile in su.

    - parte dal più alto tra difficoltà della richiesta e memoria della conversazione, saltando
      i gradini che falliscono quasi sempre (statistiche degli ultimi 30 giorni);
    - toglie i modelli che non reggono la lunghezza della conversazione;
    - permette di salire al cloud senza chiedere se c'è budget del giorno (o consenso dato)."""
    keys = [rung_key(r) for r in ladder]
    first = start_index(
        ladder,
        score=route_score(request),
        sticky=sticky_index(conversation_turns, keys),
        stats=rung_stats(await recent_turns(session)),
    )
    estimate = estimate_tokens(history, system, tools)
    remaining = [r for r in ladder[first:] if fits(r, estimate)] or ladder[first:]
    options = await load_options(session)
    if consent is not None:
        remote_ok = consent
    elif options.cloud_unlimited:
        remote_ok = True
    elif options.cloud_budget_tokens > 0:
        remote = {m.name for m in models if m.remote}
        used = await cloud_tokens_today(session, remote)
        remote_ok = options.cloud_free(used, needed_context(estimate))
    else:
        remote_ok = False
    return AutoChoice(remaining, remote_ok, options.verify_answers)
