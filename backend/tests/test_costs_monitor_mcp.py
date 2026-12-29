from pathlib import Path
from typing import Any

import httpx
import pytest
from mcp.server.mcpserver.exceptions import ToolError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agents.auto import Rung
from app.config import Settings
from app.llm.base import TextDelta, Usage
from app.llm.cli_agent import parse_claude_line
from app.llm.openai_compat import OpenAICompatProvider, _price
from tests.conftest import FakeProvider, parse_sse

PAID = {
    "name": "OR",
    "slug": "or",
    "base_url": "https://openrouter.ai/api/v1",
    "models": [
        {
            "id": "claude",
            "capabilities": ["completion", "tools"],
            "price_in": 3.0,
            "price_out": 15.0,
        }
    ],
}


def test_rung_cost_and_prices() -> None:
    rung = Rung("@or/claude", None, True, price_in=3.0, price_out=15.0)
    assert rung.cost(1_000_000, 100_000) == pytest.approx(4.5)
    assert Rung("@o/m", None, False).cost(10, 10) is None
    assert _price({"pricing": {"prompt": "0.000003"}}, "prompt") == pytest.approx(3.0)
    assert _price({}, "prompt") is None and _price({"pricing": {"prompt": "x"}}, "prompt") is None


def test_claude_code_reports_its_cost() -> None:
    raw = {
        "type": "result",
        "is_error": False,
        "result": "ok",
        "duration_ms": 5,
        "total_cost_usd": 0.0123,
        "usage": {"input_tokens": 4, "output_tokens": 2},
    }
    # Con una chiave API a pagamento il costo è una spesa vera e conta.
    assert parse_claude_line(raw, {"billed": True})[-1] == Usage(4, 2, 5, cost_usd=0.0123)
    # Con l'abbonamento (accesso nel terminale o token sk-ant-oat) è una stima: non conta nei
    # budget (visto dal vivo: «costo $2,55/$2,00» e la revisione finale saltata).
    assert parse_claude_line(raw, {})[-1] == Usage(4, 2, 5, cost_usd=None)
    from app.llm.cli_agent import billed_key

    assert billed_key("claude_code", "sk-ant-api03-x") is True
    assert billed_key("claude_code", "sk-ant-oat01-x") is False
    assert billed_key("claude_code", None) is False


async def _cloud(monkeypatch: pytest.MonkeyPatch, usage: Usage) -> None:
    async def stream(self, model, messages, **kwargs):  # noqa: ANN001, ANN003, ANN202
        yield TextDelta("dal cloud")
        yield usage

    monkeypatch.setattr(OpenAICompatProvider, "chat_stream", stream)


async def test_cost_is_recorded_and_the_monthly_limit_blocks_paid_models(
    client: httpx.AsyncClient, provider: FakeProvider, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _cloud(monkeypatch, Usage(100_000, 10_000, 50))
    await client.post("/providers", json=PAID)
    events = parse_sse(
        (await client.post("/chat", json={"model": "@or/claude", "content": "ciao"})).text
    )
    done = events[-1][1]
    assert done["cost_usd"] == pytest.approx(0.45)  # 0.1M × $3 + 0.01M × $15
    conv = (await client.get(f"/conversations/{events[0][1]['conversation_id']}")).json()
    assert conv["messages"][-1]["cost_usd"] == pytest.approx(0.45)
    # I modelli locali senza prezzo non costano nulla.
    local = parse_sse(
        (await client.post("/chat", json={"model": "qwen3:8b", "content": "ciao"})).text
    )
    assert local[-1][1]["cost_usd"] is None

    ladder = {"ladder": ["qwen3:8b", "@or/claude"], "cloud_budget_tokens": 10_000_000}
    await client.put("/settings/auto", json={**ladder, "monthly_limit_usd": 0.4})
    settings = (await client.get("/settings/auto")).json()
    assert (
        settings["spent_month_usd"] == pytest.approx(0.45) and settings["monthly_limit_usd"] == 0.4
    )
    # Scelto a mano: rifiutato con una spiegazione.
    refused = await client.post("/chat", json={"model": "@or/claude", "content": "ancora"})
    assert refused.status_code == 422
    assert "Budget esaurito: livello Globale — costo" in refused.json()["detail"]
    # In Auto il modello a pagamento sparisce dalla scala: niente scalata al cloud.
    provider.fail_models = {"qwen3:8b": "boom"}
    events = parse_sse(
        (await client.post("/chat", json={"model": "auto", "content": "aiuto"})).text
    )
    assert events[-1][0] == "error" and "non ci sono modelli più capaci" in events[-1][1]["message"]
    # Alzato il limite, Auto torna a salire da solo (budget di token del giorno).
    await client.put("/settings/auto", json={**ladder, "monthly_limit_usd": 5})
    events = parse_sse(
        (await client.post("/chat", json={"model": "auto", "content": "aiuto"})).text
    )
    assert events[-1][0] == "done" and events[-1][1]["model"] == "@or/claude"
    assert events[-1][1]["cost_usd"] == pytest.approx(0.45)


async def test_monitor_usage_and_live(
    client: httpx.AsyncClient, provider: FakeProvider, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _cloud(monkeypatch, Usage(1_000, 500, 50, gen_ms=100))
    await client.post("/providers", json=PAID)
    await client.post("/chat", json={"model": "@or/claude", "content": "ciao"})
    await client.post("/chat", json={"model": "qwen3:8b", "content": "ciao"})
    usage = (await client.get("/monitor/usage")).json()
    by_model = {m["model"]: m for m in usage["models"]}
    assert by_model["@or/claude"]["tokens_per_s"] == pytest.approx(5000.0)
    assert by_model["@or/claude"]["cost_usd"] == pytest.approx(0.0105)
    assert by_model["@ollama/qwen3:8b"]["answers"] == 1
    assert len(usage["daily"]) == 30 and usage["daily"][-1]["cost_usd"] == pytest.approx(0.0105)
    assert usage["spent_today_usd"] == pytest.approx(0.0105)

    live = (await client.get("/monitor/live")).json()
    assert live["system"]["ram_total_mb"] > 0 and isinstance(live["system"]["gpus"], list)
    assert live["ollama"] == []  # nei test Ollama è finto


async def _call(name: str, arguments: dict) -> Any:  # noqa: ANN401
    from mcp.types import CallToolResult

    from app import mcp_server

    result = await mcp_server.mcp.call_tool(name, arguments)
    assert isinstance(result, CallToolResult)
    return result


@pytest.fixture
def workspaces_dir(tmp_path: Path, settings: Settings) -> Path:
    for name in ("pubblico", "segreto"):
        (tmp_path / name).mkdir()
        (tmp_path / name / "main.py").write_text(f"def {name}_total():\n    return 42\n")
    settings.workspace_roots = [str(tmp_path)]
    return tmp_path


async def test_mcp_tools_share_only_non_local_workspaces(
    client: httpx.AsyncClient,
    workspaces_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app import mcp_server

    sessionmaker = client._transport.app.dependency_overrides  # type: ignore[attr-defined]  # noqa: SLF001
    from app.db.session import get_sessionmaker

    monkeypatch.setattr(mcp_server, "get_sessionmaker", sessionmaker[get_sessionmaker])
    public = (
        await client.post(
            "/workspaces",
            json={
                "name": "pubblico",
                "root_path": str(workspaces_dir / "pubblico"),
                "privacy_policy": "cloud_allowed",
            },
        )
    ).json()
    await client.post(
        "/workspaces", json={"name": "segreto", "root_path": str(workspaces_dir / "segreto")}
    )
    await client.post(f"/workspaces/{public['id']}/index?wait=true")

    listed = await _call("list_workspaces", {})
    assert [w["name"] for w in listed.structured_content["result"]] == ["pubblico"]

    found = await _call("search_code", {"workspace": "pubblico", "query": "pubblico total"})
    assert found.structured_content["result"][0]["path"] == "main.py"
    text = await _call("read_file", {"workspace": "pubblico", "path": "main.py"})
    assert "return 42" in text.content[0].text

    # Gli errori arrivano al client MCP come risultato di errore con questo messaggio.
    with pytest.raises(ToolError, match="solo locale"):
        await _call("read_file", {"workspace": "segreto", "path": "main.py"})
    with pytest.raises(ToolError, match="fuori dal workspace"):
        await _call("read_file", {"workspace": "pubblico", "path": "../segreto/main.py"})

    saved = await _call(
        "remember",
        {
            "content": "Nel progetto pubblico il totale vale sempre 42.",
            "kind": "decision",
            "workspace": "pubblico",
        },
    )
    assert "Ricordato" in saved.content[0].text
    recalled = await _call("recall", {"query": "totale pubblico 42", "workspace": "pubblico"})
    assert "sempre 42" in recalled.structured_content["result"][0]["content"]


async def test_mcp_endpoint_requires_the_token(
    client: httpx.AsyncClient,
    sessionmaker: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app import mcp_server
    from app.security import integrations

    monkeypatch.setattr(mcp_server, "get_sessionmaker", lambda: sessionmaker)
    monkeypatch.setattr(integrations, "get_settings", lambda: Settings(api_token="segreto"))
    await client.put("/settings/integrations/mcp", json={"enabled": True})
    response = await client.post("/mcp/", json={"jsonrpc": "2.0", "id": 1, "method": "ping"})
    assert response.status_code == 401
