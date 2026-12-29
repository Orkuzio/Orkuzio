"""Chi non deve scrivere codice: la scelta che l'utente fa da un avviso della Dashboard.

Un modello escluso salta i compiti di scrittura degli agenti in Auto (scrittura ibrida compresa);
in chat e nelle revisioni resta. «Tenuto» è il contrario: l'utente gli dà un'altra possibilità, e
l'avviso conta solo le revisioni da quel momento in poi.
"""

from dataclasses import dataclass, field
from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.auto import Rung
from app.db.models import AppSetting, utcnow

KEY = "writer_policy"
THINKING_LABEL = " + ragionamento"


@dataclass
class WriterPolicy:
    excluded: list[str] = field(default_factory=list)
    kept: dict[str, datetime] = field(default_factory=dict)


def base_name(model: str) -> str:
    """Il modello senza l'indicazione del ragionamento: si esclude il modello, non un modo."""
    return model.removesuffix(THINKING_LABEL)


async def load(session: AsyncSession) -> WriterPolicy:
    setting = await session.get(AppSetting, KEY)
    value = setting.value if setting and isinstance(setting.value, dict) else {}
    return WriterPolicy(
        excluded=[str(m) for m in value.get("excluded") or []],
        kept={m: datetime.fromisoformat(t) for m, t in (value.get("kept") or {}).items()},
    )


async def change(session: AsyncSession, model: str, action: str) -> WriterPolicy:
    """`action`: exclude | restore | keep. Rimettere un modello gli azzera anche il conto,
    altrimenti l'avviso tornerebbe subito."""
    policy = await load(session)
    model = base_name(model)
    policy.excluded = [m for m in policy.excluded if m != model]
    if action == "exclude":
        policy.excluded.append(model)
    else:
        policy.kept[model] = utcnow()
    value = {
        "excluded": policy.excluded,
        "kept": {m: t.isoformat() for m, t in policy.kept.items()},
    }
    setting = await session.get(AppSetting, KEY)
    if setting is None:
        session.add(AppSetting(key=KEY, value=value))
    else:
        setting.value = value
    await session.commit()
    return policy


def allowed(ladder: list[Rung], excluded: list[str]) -> list[Rung]:
    """La scala senza gli esclusi. Se non resta nessuno vale la scala intera: meglio un modello
    scarso che un lavoro fermo."""
    return [r for r in ladder if r.model not in excluded] or ladder
