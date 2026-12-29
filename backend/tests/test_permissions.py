"""Il confine degli strumenti vale nel backend: si esegue solo ciò che è stato offerto."""

from pathlib import Path

import httpx

from app.config import Settings
from app.llm.base import TextDelta, Usage
from tests.conftest import FakeProvider, parse_sse, tool_turn


async def test_tool_not_offered_is_blocked(
    client: httpx.AsyncClient, provider: FakeProvider, tmp_path: Path, settings: Settings
) -> None:
    secret = tmp_path / "segreto.txt"
    secret.write_text("dato riservato")
    # Chat senza workspace: nessuno strumento offerto, ma il modello ne chiama uno lo stesso.
    provider.turns = [
        tool_turn("read_file", path=str(secret)),
        [TextDelta("Non posso leggerlo."), Usage(1, 1, 1)],
    ]
    events = parse_sse(
        (await client.post("/chat", json={"model": "qwen3:8b", "content": "leggi"})).text
    )
    result = dict(events)["tool_result"]
    assert result["ok"] is False and result["display"]["status"] == "blocked"
    assert "non è disponibile" in result["preview"]
    assert "dato riservato" not in str(events)


async def test_offered_tools_still_run(
    client: httpx.AsyncClient, provider: FakeProvider, tmp_path: Path, settings: Settings
) -> None:
    root = tmp_path / "p"
    root.mkdir()
    (root / "a.txt").write_text("ciao dal file")
    settings.workspace_roots = [str(tmp_path)]
    ws = (await client.post("/workspaces", json={"name": "p", "root_path": str(root)})).json()
    provider.turns = [tool_turn("read_file", path="a.txt"), [TextDelta("Fatto."), Usage(1, 1, 1)]]
    events = parse_sse(
        (
            await client.post(
                "/chat",
                json={"workspace_id": ws["id"], "model": "qwen3:8b", "content": "leggi a.txt"},
            )
        ).text
    )
    result = dict(events)["tool_result"]
    assert result["ok"] is True and "ciao dal file" in result["preview"]


def test_debug_profile_does_not_offer_edits() -> None:
    from app.runtime import capabilities

    names = {
        t.name for t in capabilities.tools_for(capabilities.resolve(
            mode="agent", profile="debug", workspace=True, web_enabled=False
        ))
    }  # fmt: skip
    assert "propose_edit" not in names and "create_file" not in names


async def test_deleted_chat_is_forgotten_by_the_conversation_memory(
    client: httpx.AsyncClient, provider: FakeProvider
) -> None:
    from sqlalchemy import delete

    from app.db.models import IndexedTurn
    from app.indexer.service import get_indexer

    indexer = get_indexer()
    assert indexer is not None
    provider.turns = [[TextDelta("Il cane si chiama Bobby e ha tre anni."), Usage(1, 1, 1)]]
    events = parse_sse(
        (
            await client.post(
                "/chat", json={"model": "qwen3:8b", "content": "come si chiama il mio cane Bobby?"}
            )
        ).text
    )
    conversation_id = dict(events)["meta"]["conversation_id"]
    found = await indexer.search_turns("cane Bobby", workspace_id=None)
    assert any(h.conversation_id == conversation_id for h in found)

    assert (await client.delete(f"/conversations/{conversation_id}")).status_code == 204
    after = await indexer.search_turns("cane Bobby", workspace_id=None)
    assert not any(h.conversation_id == conversation_id for h in after)

    # Orfano lasciato da un'eliminazione che non ha potuto toccare Qdrant: il controllo lo toglie.
    provider.turns = [[TextDelta("Il gatto si chiama Miro."), Usage(1, 1, 1)]]
    parse_sse(
        (await client.post("/chat", json={"model": "qwen3:8b", "content": "il gatto Miro?"})).text
    )
    async with indexer.sessionmaker() as session:
        await session.execute(delete(IndexedTurn))
        await session.commit()
    assert (await indexer.prune_orphans())["turns"] == 1
    assert await indexer.search_turns("gatto Miro", workspace_id=None) == []
