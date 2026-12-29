"""Configurazione iniziale guidata: quando si apre, cosa propone e cosa lascia impostato."""

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agents.auto import DEFAULT_LADDER, load_ladder, save_ladder
from app.db.models import AppSetting
from app.indexer.service import load_memory_settings
from app.llm.base import ModelInfo, ProviderError, RemoteModel
from app.services import setup
from tests.conftest import FakeProvider

Sessions = async_sessionmaker[AsyncSession]
SMALL = ModelInfo("@ollama/qwen3:4b", "ollama", ["completion", "tools", "thinking"])
CLOUD = ModelInfo("@or/claude", "or", ["completion", "tools"], remote=True)


def same(ref: str) -> str:
    return ref


async def test_only_a_new_install_opens_the_guide(sessionmaker: Sessions) -> None:
    async with sessionmaker() as session:
        await setup.mark_new_install(session)
        assert await setup.pending(session)
        await setup.finish(session, [], None, same, "bge-m3")
        await setup.mark_new_install(session)  # riavvio
        assert not await setup.pending(session)


async def test_who_updates_does_not_see_the_guide(sessionmaker: Sessions) -> None:
    async with sessionmaker() as session:
        session.add(AppSetting(key="providers_seeded", value=True))
        await session.commit()
        await setup.mark_new_install(session)
        assert not await setup.pending(session)
        known = ModelInfo("@ollama/gemma3:12b", "ollama", ["completion"])
        await setup.finish(session, [SMALL, known], SMALL.name, same, "bge-m3")
        assert await load_ladder(session) == DEFAULT_LADDER  # le sue scelte restano


async def test_a_ladder_without_any_available_model_is_rebuilt(sessionmaker: Sessions) -> None:
    """Scollegato il server, la scala elenca ancora i suoi modelli: Auto non potrebbe rispondere."""
    async with sessionmaker() as session:
        await save_ladder(session, ["@ollama/del-server:70b"])
        await setup.finish(session, [], None, same, "bge-m3")
        assert await load_ladder(session) == ["@ollama/del-server:70b"]  # niente da proporre
        await setup.finish(session, [SMALL], None, same, "bge-m3")
        assert await load_ladder(session) == [SMALL.name, f"{SMALL.name}+think"]


async def test_who_updates_without_models_sees_the_guide_once(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def nothing(_provider: object) -> list[ModelInfo]:
        return []

    async def linked(session: AsyncSession) -> object:
        return object()

    assert (await client.get("/setup")).json()["pending"] is False  # i modelli ci sono
    monkeypatch.setattr("app.api.routes.setup._models", nothing)
    with monkeypatch.context() as patch:  # su un host i modelli li dà il server
        patch.setattr("app.api.routes.setup.load_link", linked)
        state = (await client.get("/setup")).json()
        assert state["host"] and not state["pending"]
    assert (await client.get("/setup")).json()["pending"] is True
    await client.post("/setup/finish", json={})  # «Salta»
    assert (await client.get("/setup")).json()["pending"] is False


@pytest.mark.parametrize(
    ("vram", "ram", "best"),
    [(16, 32, "qwen3:8b"), (6, 32, "qwen3:4b"), (None, 16, "qwen3:8b"), (None, 8, "qwen3:4b")],
)
def test_the_suggested_model_fits_the_computer(vram: float | None, ram: float, best: str) -> None:
    [recommended] = [m["tag"] for m in setup.starter_models(vram, ram) if m["recommended"]]
    assert recommended == best


async def test_auto_starts_from_the_models_that_exist(sessionmaker: Sessions) -> None:
    """La scala predefinita elenca modelli che un utente nuovo può non avere."""
    async with sessionmaker() as session:
        await setup.mark_new_install(session)
        await setup.finish(session, [SMALL, CLOUD], SMALL.name, same, "bge-m3")
        assert await load_ladder(session) == [SMALL.name, f"{SMALL.name}+think", CLOUD.name]
        assert (await load_memory_settings(session, "bge-m3")).extraction_model == SMALL.name
        # Rifatta dopo: la scala dell'utente non cambia.
        await save_ladder(session, [CLOUD.name])
        await setup.finish(session, [SMALL, CLOUD], SMALL.name, same, "bge-m3")
        assert await load_ladder(session) == [CLOUD.name]


async def test_cloud_only_never_moves_the_memory_to_the_cloud(sessionmaker: Sessions) -> None:
    async with sessionmaker() as session:
        await setup.mark_new_install(session)
        await setup.finish(session, [CLOUD], None, same, "bge-m3")
        assert await load_ladder(session) == [CLOUD.name]
        assert (await load_memory_settings(session, "bge-m3")).extraction_model == "qwen3:8b"


def test_the_ladder_keeps_installed_defaults_and_picks_one_that_uses_tools() -> None:
    plain = ModelInfo("@ollama/gemma3:12b", "ollama", ["completion", "vision"])
    embed = ModelInfo("@ollama/bge-m3:latest", "ollama", ["embedding"])
    assert setup.starting_ladder(DEFAULT_LADDER, [plain, embed], None, same) == [plain.name]
    other = ModelInfo("@ollama/altro:9b", "ollama", ["completion", "tools"])
    basic = ModelInfo("@ollama/base:7b", "ollama", ["completion"])
    assert setup.starting_ladder(DEFAULT_LADDER, [basic, other], None, same) == [other.name]
    assert setup.starting_ladder(DEFAULT_LADDER, [], None, same) == []


async def test_ollama_started_later_gives_its_models(
    client: httpx.AsyncClient, sessionmaker: Sessions, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[str] = []

    async def discover(kind, name, url, key, models_url=None):  # noqa: ANN001, ANN202
        asked.append(url)
        if "spento" in url:
            raise ProviderError("Ollama non raggiungibile")
        return [RemoteModel("qwen3:4b", ["completion", "tools"]),
                RemoteModel("bge-m3:latest", ["embedding"])]  # fmt: skip

    monkeypatch.setattr(setup, "discover", discover)
    monkeypatch.setattr("app.api.routes.setup.discover", discover)
    async with sessionmaker() as session:
        provider = await setup.lib.local_ollama(session)
        assert provider is not None
        provider.models = []
        await session.commit()

    refused = await client.post("/setup/ollama", json={"base_url": "http://spento:11434"})
    assert refused.status_code == 502
    assert (await client.post("/setup/ollama", json={"base_url": "file:///x"})).status_code == 422
    done = await client.post("/setup/ollama", json={"base_url": "http://altro:11434/"})
    assert done.status_code == 204 and asked[-1] == "http://altro:11434"
    async with sessionmaker() as session:
        saved = await setup.lib.local_ollama(session)
        assert saved is not None and saved.base_url == "http://altro:11434"
        assert [m["id"] for m in saved.models] == ["qwen3:4b"]  # niente embedding in chat
    state = (await client.get("/setup")).json()
    assert state["pending"] is False and state["ollama"]["reachable"]
    assert state["memory_model"] == {"tag": "bge-m3:latest", "size_gb": 1.2, "installed": True}


async def test_with_only_cloud_auto_asks_before_the_first_answer(
    client: httpx.AsyncClient, provider: FakeProvider
) -> None:
    from tests.conftest import parse_sse

    await client.put("/settings/auto", json={"ladder": ["kimi:cloud"]})
    text = (await client.post("/chat", json={"model": "auto", "content": "ciao"})).text
    assert parse_sse(text)[-1][0] == "escalation_request" and not provider.calls
