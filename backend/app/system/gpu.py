"""Priorità sulla GPU (piano, evoluzione 2): prima la chat, poi il tavolo, poi il background.

Non è uno scheduler di kernel: è un accordo tra le parti dell'app che usano la stessa scheda.
- La chat e il tavolo segnano quando sono attivi (`busy("chat")`, `busy("team")`).
- I lavori in background aspettano che siano fermi da `QUIET_S` secondi (`wait_for_quiet`);
  se la chat riparte mentre un lavoro gira, il lavoro viene interrotto e rimesso in coda.
- Le richieste interattive tengono il modello caricato più a lungo (`keep_alive`), quelle di
  background no: così il modello della chat non viene scaricato per far posto all'estrazione.
"""

import asyncio
import contextlib
import contextvars
import time
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import Literal

Level = Literal["chat", "team", "background"]
QUIET_S = 20.0
# Per quanto Ollama tiene in memoria il modello dopo una richiesta, per livello.
KEEP_ALIVE: dict[Level, str | None] = {"chat": "30m", "team": "15m", "background": None}

current: contextvars.ContextVar[Level] = contextvars.ContextVar("gpu_level", default="chat")


class Activity:
    def __init__(self) -> None:
        self.active: dict[Level, int] = {"chat": 0, "team": 0, "background": 0}
        self.last_end: dict[Level, float] = {"chat": 0.0, "team": 0.0, "background": 0.0}
        self._changed = asyncio.Event()
        # Chiamate quando parte qualcosa di interattivo (il runner interrompe il lavoro).
        self.on_interactive: list[Callable[[], None]] = []

    def _notify(self) -> None:
        self._changed.set()
        self._changed = asyncio.Event()

    @asynccontextmanager
    async def busy(self, level: Level) -> AsyncIterator[None]:
        token = current.set(level)
        self.active[level] += 1
        if level != "background":
            for callback in list(self.on_interactive):
                callback()
        self._notify()
        try:
            yield
        finally:
            self.active[level] -= 1
            self.last_end[level] = time.monotonic()
            # Un generatore chiuso da un altro contesto (client disconnesso) non può fare reset.
            with contextlib.suppress(ValueError):
                current.reset(token)
            self._notify()

    def working(self) -> bool:
        """Qualcosa è al lavoro adesso: una risposta in chat, il tavolo o un lavoro in coda."""
        return any(self.active.values())

    def interactive_busy(self) -> bool:
        return bool(self.active["chat"] or self.active["team"])

    def quiet_for(self) -> float:
        """Secondi da quando chat e tavolo sono fermi (0 se sono attivi)."""
        if self.interactive_busy():
            return 0.0
        last = max(self.last_end["chat"], self.last_end["team"])
        return time.monotonic() - last if last else float("inf")

    async def wait_for_quiet(self, quiet_s: float = QUIET_S) -> None:
        while True:
            remaining = quiet_s - self.quiet_for()
            if remaining <= 0:
                return
            changed = self._changed
            # Si riguarda quando cambia qualcosa o quando l'attesa è finita.
            timeout = None if self.interactive_busy() else remaining
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(changed.wait(), timeout)

    def snapshot(self) -> dict[str, object]:
        quiet = self.quiet_for()
        return {
            "chat": self.active["chat"],
            "team": self.active["team"],
            "background": self.active["background"],
            "quiet_s": None if quiet == float("inf") else round(quiet, 1),
            "background_allowed": quiet >= QUIET_S,
        }


activity = Activity()


def keep_alive() -> str | None:
    return KEEP_ALIVE[current.get()]
