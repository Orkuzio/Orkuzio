"""Modalità Auto: scelta del modello e scalata (piano, fase 1b).

La scala è una lista ordinata dal modello più leggero al più capace. Per ogni richiesta si
tengono solo i gradini adatti (strumenti se c'è un workspace, vision se ci sono immagini,
niente remoti per i workspace solo locali) e si parte dal primo. Se il modello non ce la fa
si sale: tra modelli locali da soli, verso un remoto solo dopo la conferma dell'utente.
"""

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import AppSetting
from app.llm.base import ModelInfo

AUTO = "auto"
THINK_SUFFIX = "+think"
LADDER_KEY = "auto_ladder"

# Riferiti al provider "ollama" creato al primo avvio; i modelli assenti vengono saltati.
DEFAULT_LADDER = [
    "@ollama/qwen3:8b",
    "@ollama/qwen3:8b+think",
    "@ollama/gemma3:12b",
    "@ollama/llama3.2-vision:latest",
    "@ollama/mistral-small:24b",
]

MAX_CONSECUTIVE_TOOL_ERRORS = 3
MAX_SAME_CALL = 3
# Modifiche non riuscite nello stesso gradino, anche non di fila: una lettura riuscita tra un
# errore e l'altro azzerava il conteggio (visto dal vivo: 5 propose_edit fallite su qwen3:8b).
MAX_EDIT_ERRORS = 3
EDIT_TOOL_NAMES = frozenset({"propose_edit", "create_file", "propose_patch"})
# Ricerche di fila senza leggere né modificare: il modello cerca senza concludere.
MAX_SEARCH_STREAK = 6
SEARCH_TOOL_NAMES = frozenset({"search", "semantic_search", "list_dir", "search_history"})


@dataclass(frozen=True)
class Rung:
    model: str
    think: bool | None
    remote: bool
    capabilities: frozenset[str] = field(default_factory=frozenset)
    # Contesto massimo del modello in token, se il provider lo dichiara.
    context: int | None = None
    # Dollari per milione di token (per i costi); None = gratis o sconosciuto.
    price_in: float | None = None
    price_out: float | None = None

    def cost(self, tokens_in: int | None, tokens_out: int | None) -> float | None:
        if self.price_in is None and self.price_out is None:
            return None
        return (
            (tokens_in or 0) * (self.price_in or 0) + (tokens_out or 0) * (self.price_out or 0)
        ) / 1e6

    @property
    def label(self) -> str:
        return f"{self.model} + ragionamento" if self.think else self.model


def parse_entry(entry: str) -> tuple[str, bool]:
    entry = entry.strip()
    if entry.endswith(THINK_SUFFIX):
        return entry.removesuffix(THINK_SUFFIX), True
    return entry, False


def rung_for(info: ModelInfo, think: bool | None) -> Rung:
    return Rung(info.name, think, info.remote, frozenset(info.capabilities), info.context_length,
                info.price_in, info.price_out)  # fmt: skip


def build_ladder(
    entries: list[str],
    models: list[ModelInfo],
    *,
    needs_tools: bool,
    needs_vision: bool,
    allow_remote: bool,
    normalize: Callable[[str], str] = lambda ref: ref,
) -> list[Rung]:
    by_name = {m.name: m for m in models}
    ladder: list[Rung] = []
    for entry in entries:
        name, wants_think = parse_entry(entry)
        info = by_name.get(normalize(name))
        if info is None:
            continue
        caps = set(info.capabilities)
        # Solo modelli che fanno chat (visto dal vivo: un modello «decision» finito nella scala,
        # «does not support chat» al primo uso).
        if not caps & {"completion", "agent"}:
            continue
        # Un agente CLI (Claude Code, Copilot) usa i propri strumenti: vale come "tools".
        has_tools = bool(caps & {"tools", "agent"})
        if (needs_tools and not has_tools) or (needs_vision and "vision" not in caps):
            continue
        if info.remote and not allow_remote:
            continue
        if wants_think and "thinking" not in caps:
            continue
        # Senza "+think" un modello che ragiona di default viene usato con il ragionamento spento.
        think = True if wants_think else (False if "thinking" in caps else None)
        rung = rung_for(info, think)
        if rung not in ladder:
            ladder.append(rung)
    return ladder


def requirements_text(needs_tools: bool, needs_vision: bool) -> str:
    needs = [n for n, on in (("strumenti", needs_tools), ("immagini (vision)", needs_vision)) if on]
    return " e ".join(needs) or "chat"


OPTIONS_KEY = "auto_options"


@dataclass(frozen=True)
class AutoOptions:
    # Token cloud al giorno che Auto può usare senza chiedere (0 = chiede sempre).
    cloud_budget_tokens: int = 0
    # Fa controllare ogni risposta dal modello del gradino successivo (più lento).
    verify_answers: bool = False
    # Tetto di spesa del mese in dollari (0 = nessuno): raggiunto, niente modelli a pagamento.
    monthly_limit_usd: float = 0.0
    # Cloud senza limite: Auto sale al cloud senza chiedere e senza tetto di token al giorno
    # (restano la privacy del workspace e il tetto di spesa del mese).
    cloud_unlimited: bool = False
    # A lavoro finito in chat, un secondo passaggio confronta il codice con la richiesta.
    judge_goal: bool = True

    @property
    def cloud_automatic(self) -> bool:
        """Auto può salire al cloud senza chiedere."""
        return self.cloud_unlimited or self.cloud_budget_tokens > 0

    def cloud_free(self, used_today: int = 0, needed: int = 0) -> bool:
        """Il cloud si può usare senza chiedere: senza limite, o dentro il budget del giorno."""
        if self.cloud_unlimited:
            return True
        return self.cloud_budget_tokens > 0 and used_today + needed <= self.cloud_budget_tokens


CAP_NEEDED = (
    "Prima imposta il tetto di spesa del mese (Impostazioni → Modalità Auto): senza, il cloud "
    "automatico potrebbe costare più del previsto"
)


def cloud_needs_cap(new: AutoOptions, saved: AutoOptions) -> bool:
    """Il cloud senza conferma si accende, o si allarga, solo con un tetto di spesa del mese. Chi lo
    usava già senza tetto resta com'è e può salvare le altre impostazioni."""
    if new.monthly_limit_usd > 0 or not new.cloud_automatic:
        return False
    if saved.monthly_limit_usd > 0:
        return True  # tolto il tetto lasciando il cloud automatico
    return not saved.cloud_unlimited and (
        new.cloud_unlimited or new.cloud_budget_tokens > saved.cloud_budget_tokens
    )


async def load_options(session: AsyncSession) -> AutoOptions:
    setting = await session.get(AppSetting, OPTIONS_KEY)
    value = setting.value if setting and isinstance(setting.value, dict) else {}
    return AutoOptions(
        cloud_budget_tokens=max(0, int(value.get("cloud_budget_tokens") or 0)),
        verify_answers=bool(value.get("verify_answers")),
        monthly_limit_usd=max(0.0, float(value.get("monthly_limit_usd") or 0)),
        cloud_unlimited=bool(value.get("cloud_unlimited")),
        judge_goal=bool(value.get("judge_goal", True)),
    )


async def save_options(session: AsyncSession, options: AutoOptions) -> None:
    value = {"cloud_budget_tokens": options.cloud_budget_tokens,
             "verify_answers": options.verify_answers,
             "monthly_limit_usd": options.monthly_limit_usd,
             "cloud_unlimited": options.cloud_unlimited,
             "judge_goal": options.judge_goal}  # fmt: skip
    setting = await session.get(AppSetting, OPTIONS_KEY)
    if setting is None:
        session.add(AppSetting(key=OPTIONS_KEY, value=value))
    else:
        setting.value = value
    await session.commit()


async def load_ladder(session: AsyncSession) -> list[str]:
    setting = await session.get(AppSetting, LADDER_KEY)
    value = setting.value if setting else None
    if isinstance(value, list) and all(isinstance(v, str) for v in value) and value:
        return value
    return list(DEFAULT_LADDER)


async def save_ladder(session: AsyncSession, ladder: list[str]) -> None:
    setting = await session.get(AppSetting, LADDER_KEY)
    if setting is None:
        session.add(AppSetting(key=LADDER_KEY, value=ladder))
    else:
        setting.value = ladder
    await session.commit()


class EscalationMonitor:
    """Riconosce quando il modello corrente sta girando a vuoto con gli strumenti."""

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self.consecutive_errors = 0
        self.edit_errors = 0
        self.search_streak = 0
        self.seen: dict[str, int] = {}

    @property
    def gave_up_editing(self) -> bool:
        """Il modello non riesce a modificare: quello che ha proposto si ritira."""
        return self.edit_errors >= MAX_EDIT_ERRORS

    def on_tool_result(self, name: str, arguments: dict[str, Any], ok: bool) -> str | None:
        self.consecutive_errors = 0 if ok else self.consecutive_errors + 1
        if name in EDIT_TOOL_NAMES and not ok:
            self.edit_errors += 1  # contato anche quando scatta l'altro limite qui sotto
        if self.consecutive_errors >= MAX_CONSECUTIVE_TOOL_ERRORS:
            return f"{self.consecutive_errors} errori di strumento di fila"
        if self.edit_errors >= MAX_EDIT_ERRORS:
            return f"{self.edit_errors} modifiche non riuscite"
        self.search_streak = self.search_streak + 1 if name in SEARCH_TOOL_NAMES else 0
        if self.search_streak >= MAX_SEARCH_STREAK:
            return f"{self.search_streak} ricerche di fila senza leggere né modificare"
        if name in EDIT_TOOL_NAMES and ok:
            # Ritirare, riscrivere e ritirare di nuovo è correggersi, non ripetersi: a ripetersi
            # sarebbe la stessa scrittura, che resta contata.
            self.seen = {k: n for k, n in self.seen.items() if not k.startswith("withdraw_edit")}
        key = name + json.dumps(arguments, sort_keys=True, default=str)
        self.seen[key] = self.seen.get(key, 0) + 1
        if self.seen[key] >= MAX_SAME_CALL:
            return f"ripete la stessa chiamata ({name}) senza progressi"
        return None
