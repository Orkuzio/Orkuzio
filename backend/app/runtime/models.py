"""Da quale modello parte un agente in Auto: stessa regola per chat e tavolo."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.auto import Rung
from app.agents.routing import rung_key
from app.agents.specialists import SpecialistInfo
from app.llm.base import ChatMessage, ModelInfo


@dataclass
class ModelChoice:
    ladder: list[Rung]
    remote_ok: bool
    verify: bool
    auto_start: str
    note: str = ""  # perché parte dal modello preferito (o perché no)


async def choose_models(
    session: AsyncSession,
    ladder: list[Rung],
    history: list[ChatMessage],
    system: str,
    tools: list[dict[str, object]],
    request: str,
    models: list[ModelInfo],
    *,
    turns: list[Any] | None = None,
    specialist: SpecialistInfo | None = None,
    normalize: Callable[[str], str] = lambda ref: ref,
    consent: bool | None = None,
) -> ModelChoice:
    """Gradini di partenza in Auto (difficoltà, memoria della conversazione, lunghezza, cloud);
    il modello preferito dello specialista, se usabile, diventa il primo."""
    from app.services.chat.auto import choose_auto_start, prefer_model

    choice = await choose_auto_start(
        session, ladder, history, system, tools, request, turns or [], models, consent=consent
    )
    chosen, note = choice.ladder, ""
    if specialist is not None and specialist.model not in ("", "auto"):
        chosen, used = prefer_model(ladder, chosen, specialist.model, normalize)
        note = (
            f"parte dal suo modello preferito {specialist.model}"
            if used
            else f"modello preferito {specialist.model} non usabile qui (privacy o capacità)"
        )
    return ModelChoice(chosen, choice.remote_ok, choice.verify, rung_key(chosen[0]), note)
