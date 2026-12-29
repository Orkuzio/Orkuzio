from pathlib import Path

import httpx
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.models import Conversation, Fact, Provider, Task, Team
from tests.conftest import FakeProvider, parse_sse


async def _count(sessionmaker: async_sessionmaker[AsyncSession], model: type) -> int:
    async with sessionmaker() as session:
        return int(await session.scalar(select(func.count()).select_from(model)) or 0)


async def test_reset_by_scope_keeps_providers(
    client: httpx.AsyncClient,
    provider: FakeProvider,
    sessionmaker: async_sessionmaker[AsyncSession],
    tmp_path: Path,
) -> None:
    parse_sse((await client.post("/chat", json={"model": "qwen3:8b", "content": "ciao"})).text)
    await client.post("/memory/facts", json={"content": "Emanuele preferisce le risposte brevi"})
    await client.post("/tasks", json={"title": "Scrivere i test"})
    preview = (await client.get("/admin/reset")).json()
    assert preview["conversations"] == 1 and preview["memory"] == 1 and preview["tasks"] == 1

    # Senza la parola di conferma non si cancella niente.
    refused = await client.post("/admin/reset", json={"scopes": ["memory"], "confirm": "si"})
    assert refused.status_code == 422
    assert await _count(sessionmaker, Fact) == 1

    done = await client.post(
        "/admin/reset",
        json={"scopes": ["conversations", "memory"], "confirm": "RESET", "backup": False},
    )
    assert done.status_code == 200, done.text
    assert done.json()["counts"]["conversations"] == 1
    assert await _count(sessionmaker, Conversation) == 0
    assert await _count(sessionmaker, Fact) == 0
    assert await _count(sessionmaker, Task) == 1  # ambito non scelto: resta
    assert await _count(sessionmaker, Provider) == 1  # provider e chiavi non si toccano mai


async def test_reset_teams_leaves_a_default_table(
    client: httpx.AsyncClient, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    await client.post("/teams", json={"name": "Prova"})
    await client.post("/teams", json={"name": "Altro"})
    done = await client.post(
        "/admin/reset", json={"scopes": ["teams", "tasks"], "confirm": "RESET", "backup": False}
    )
    assert done.status_code == 200, done.text
    async with sessionmaker() as session:
        names = list(await session.scalars(select(Team.name)))
    assert names == ["Il mio team"]
