"""Cosa può lavorare in parallelo: i modelli cloud sì; quelli locali in fila per server (due
modelli sulla stessa GPU non stanno insieme in VRAM, due server diversi lavorano insieme)."""

import asyncio
from collections import defaultdict
from collections.abc import Callable

from app.agents.auto import Rung


class Lanes:
    def __init__(self, server_of: Callable[[str], str] = lambda ref: "local") -> None:
        self._server_of = server_of
        self._locks: dict[str, asyncio.Lock] = defaultdict(asyncio.Lock)

    def lock_for(self, rung: Rung) -> asyncio.Lock | None:
        return None if rung.remote else self._locks[self._server_of(rung.model)]
