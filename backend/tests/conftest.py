import hashlib
import json
import math
from collections.abc import AsyncIterator, Callable, Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from qdrant_client import AsyncQdrantClient
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.config import Settings, get_settings
from app.db.models import AppSetting, Base, Provider
from app.db.session import get_session, get_sessionmaker
from app.indexer.service import Indexer, set_indexer
from app.llm.base import (
    ChatEvent,
    ChatMessage,
    ModelInfo,
    ProviderError,
    TextDelta,
    ThinkingDelta,
    ToolCall,
    ToolCallDelta,
    Usage,
)
from app.llm.registry import ModelRegistry, make_client
from app.main import create_app
from app.memory.service import Memory, set_memory
from app.security import auth
from app.security.secrets import _fernet
from app.services.chat import judge
from app.services.retrieval import words


class FakeProvider:
    """Provider scriptato: `turns` è una lista di risposte, una per chiamata a chat_stream.
    Finiti i turni scriptati usa la risposta di default (thinking + "Ciao Emanuele")."""

    name = "fake"

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.reply = ["Ciao", " Emanuele"]
        self.turns: list[list[ChatEvent]] = []
        self.fail: str | None = None
        # Errori per singolo modello, per provare la scalata della modalità Auto.
        self.fail_models: dict[str, str] = {}
        self.embedded = 0
        # Il giudice sull'obiettivo risponde a parte, per non consumare le risposte scriptate:
        # riceve la domanda e restituisce il testo. Le sue chiamate stanno in `judged`.
        self.judge: Callable[[str], str] = lambda _question: "ESITO: RISPETTATA"
        self.judged: list[str] = []

    async def aclose(self) -> None:
        pass

    async def list_models(self) -> list[ModelInfo]:
        return [
            ModelInfo("qwen3:8b", "fake", ["completion", "tools", "thinking"]),
            ModelInfo("llama3:latest", "fake", ["completion"]),
            ModelInfo("gemma3:12b", "fake", ["completion", "vision"]),
            ModelInfo("llama3.2-vision:latest", "fake", ["completion", "tools", "vision"]),
            ModelInfo("bge-m3:latest", "fake", ["embedding"]),
            ModelInfo("kimi:cloud", "fake", ["completion", "tools"], remote=True),
            # Agente CLI locale (come Claude Code, ma senza cloud): strumenti propri, sola lettura.
            ModelInfo("agente-cli", "fake", ["completion", "agent"]),
        ]

    async def embed(self, model: str, texts: list[str]) -> list[list[float]]:
        """Embedding finto ma coerente: le parole in comune avvicinano i testi."""
        self.embedded += len(texts)
        return [fake_vector(t) for t in texts]

    async def chat_stream(
        self,
        model: str,
        messages: list[ChatMessage],
        *,
        think: bool | None = None,
        tools: list[dict[str, Any]] | None = None,
        num_ctx: int | None = None,
        workdir: str | None = None,
    ) -> AsyncIterator[ChatEvent]:
        if messages and messages[0].content.startswith(judge.SYSTEM) and not self.fail:
            self.judged.append(messages[-1].content)
            yield TextDelta(self.judge(messages[-1].content))
            yield Usage(tokens_in=7, tokens_out=3, duration_ms=10)
            return
        self.calls.append(
            {"model": model, "messages": list(messages), "think": think, "tools": tools,
             "num_ctx": num_ctx, "workdir": workdir}
        )  # fmt: skip
        if self.fail:
            raise ProviderError(self.fail)
        if model in self.fail_models:
            raise ProviderError(self.fail_models[model])
        if self.turns:
            for event in self.turns.pop(0):
                yield event
            return
        yield ThinkingDelta("hmm")
        for part in self.reply:
            yield TextDelta(part)
        yield Usage(tokens_in=12, tokens_out=2, duration_ms=150)


EMBED_DIM = 64


def fake_vector(text: str) -> list[float]:
    vector = [0.0] * EMBED_DIM
    for word in words(text):
        vector[int(hashlib.md5(word.encode()).hexdigest(), 16) % EMBED_DIM] += 1.0
    norm = math.sqrt(sum(v * v for v in vector)) or 1.0
    return [v / norm for v in vector]


def tool_turn(name: str, **arguments: Any) -> list[ChatEvent]:
    return [ToolCallDelta(ToolCall(f"call_{name}", name, arguments)), Usage(10, 5, 100)]


@pytest.fixture(autouse=True)
def data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """Chiave di cifratura e allegati in una cartella temporanea per ogni test."""
    path = tmp_path / "data"
    monkeypatch.setenv("AIORCH_DATA_DIR", str(path))
    # Nei test nessuno risponde a «budget esaurito: continuo?»: si ferma subito, come prima.
    monkeypatch.setenv("AIORCH_TEAM_BUDGET_WAIT_S", "0")
    get_settings.cache_clear()
    _fernet.cache_clear()
    auth.reset_cache()
    yield path
    get_settings.cache_clear()
    _fernet.cache_clear()
    auth.reset_cache()


@pytest.fixture(autouse=True)
def clean_policy() -> Iterator[None]:
    """Arresto di emergenza e contaminazioni della policy: nuovi per ogni test."""
    from app.security import policy

    policy._stop = None  # noqa: SLF001
    policy._tainted.clear()  # noqa: SLF001
    yield
    policy._stop = None  # noqa: SLF001
    policy._tainted.clear()  # noqa: SLF001


@pytest.fixture(autouse=True)
def fresh_model_health() -> Iterator[None]:
    """I modelli in errore di un test non vengono saltati in quello dopo."""
    from app.runtime import model_health

    model_health.clear()
    yield
    model_health.clear()


@pytest.fixture(autouse=True)
def no_docker(monkeypatch: pytest.MonkeyPatch) -> None:
    """I test non dipendono da Docker: la sandbox è spenta, salvo dove la si simula."""
    from app.tools import commands

    monkeypatch.setattr(commands, "sandbox_ready", lambda: False)


@pytest.fixture
def settings() -> Settings:
    return Settings(database_url="sqlite+aiosqlite://", api_token="", default_model="qwen3:8b",
                    team_budget_wait_s=0)  # fmt: skip


@pytest.fixture
def provider() -> FakeProvider:
    return FakeProvider()


@pytest.fixture
async def sessionmaker() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_async_engine(
        "sqlite+aiosqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )

    # SQLite non controlla le chiavi esterne se non lo si chiede: Postgres sì, e i test devono
    # accorgersene (es. agenti inseriti prima delle loro sezioni).
    @event.listens_for(engine.sync_engine, "connect")
    def _foreign_keys(dbapi_connection, _record) -> None:  # noqa: ANN001
        dbapi_connection.execute("PRAGMA foreign_keys=ON")

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


@pytest.fixture
async def client(
    settings: Settings,
    provider: FakeProvider,
    sessionmaker: async_sessionmaker[AsyncSession],
) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app()
    # Il fake prende il posto del client Ollama; gli altri tipi restano quelli veri.
    registry = ModelRegistry(
        lambda kind, name, url, key: (
            provider if kind == "ollama" else make_client(kind, name, url, key)
        )
    )
    async with sessionmaker() as session:
        session.add(
            Provider(
                slug="ollama",
                name="Ollama",
                kind="ollama",
                base_url="http://ollama.test:11434",
                remote=False,
                models=[
                    {"id": m.name, "capabilities": m.capabilities, "remote": m.remote}
                    for m in await provider.list_models()
                ],
            )
        )
        session.add(AppSetting(key="providers_seeded", value=True))
        # Ricordi nuovi subito attivi nei test che non provano la revisione (test_memory_review).
        session.add(AppSetting(key="memory_settings", value={"review_mode": "off"}))
        await session.commit()
        await registry.reload(session)
        from app.agents.specialists import load_registry, seed_specialists

        await seed_specialists(session)
        await load_registry(session)
    app.state.provider = registry
    indexer = Indexer(registry, sessionmaker, AsyncQdrantClient(location=":memory:"), "bge-m3")
    indexer.inline_turns = True
    app.state.indexer = indexer
    set_indexer(indexer)
    memory = Memory(indexer, sessionmaker)
    memory.auto_extract = False  # ogni estrazione è una chiamata al modello: solo dove serve
    app.state.memory = memory
    set_memory(memory)

    async def session_override() -> AsyncIterator[AsyncSession]:
        async with sessionmaker() as session:
            yield session

    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_sessionmaker] = lambda: sessionmaker
    app.dependency_overrides[get_session] = session_override
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c
    set_memory(None)
    set_indexer(None)
    await indexer.aclose()
    await registry.set_configured([])


def parse_sse(body: str, *, with_usage: bool = False) -> list[tuple[str, Any]]:
    """Restituisce [(evento, dati JSON)] da un corpo text/event-stream. Le statistiche per passo
    (`step_usage`, per l'Agent Monitor) si saltano, salvo `with_usage`: così le sequenze di
    eventi dei test restano leggibili."""
    events: list[tuple[str, Any]] = []
    for block in body.split("\n\n"):
        name, data = "message", None
        for line in block.splitlines():
            if line.startswith("event:"):
                name = line[6:].strip()
            elif line.startswith("data:"):
                data = json.loads(line[5:].strip())
        if data is not None and (with_usage or name != "step_usage"):
            events.append((name, data))
    return events
