"""Nodo server (condivide i modelli) e nodo host (li usa)."""

import json

import httpx

from app.llm.ollama import OllamaProvider
from app.sharing import store
from app.sharing.gateway import create_gateway

TAGS = {"models": [{"name": "qwen3:8b"}, {"name": "big:cloud", "remote_host": "ollama.com"}]}


class Registry:
    async def context_limit(self, ref: str) -> int:
        return 4096


def _ollama(request: httpx.Request) -> httpx.Response:
    if request.url.path == "/api/tags":
        return httpx.Response(200, json=TAGS)
    assert "authorization" not in request.headers  # il token non arriva a Ollama
    if request.url.path == "/api/show":
        return httpx.Response(200, json={"capabilities": ["completion"]})
    body = json.loads(request.content)
    return httpx.Response(200, content=json.dumps({"model": body["model"], "done": True}) + "\n")


async def test_gateway_gives_only_local_models_to_known_hosts(client, sessionmaker):
    app = create_gateway(sessionmaker, Registry(), httpx.MockTransport(_ollama))  # type: ignore[arg-type]
    gateway = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://server")

    added = (await client.post("/node/hosts", json={"name": "portatile"})).json()
    token = added["token"]
    assert token.startswith("aiorch_node_")
    auth = {"Authorization": f"Bearer {token}"}

    # Spenta: nemmeno il token giusto.
    assert (await gateway.get("/api/tags", headers=auth)).status_code == 401
    assert (await client.put("/node/sharing", json={"enabled": True})).json()["sharing"] is True

    assert (await gateway.get("/api/tags")).status_code == 401
    listed = (await gateway.get("/api/tags", headers=auth)).json()["models"]
    assert [m["name"] for m in listed] == ["qwen3:8b"]

    shown = await gateway.post("/api/show", headers=auth, json={"model": "qwen3:8b"})
    assert shown.json()["aiorch_context_limit"] == 4096
    chat = await gateway.post("/api/chat", headers=auth, json={"model": "qwen3:8b"})
    assert chat.status_code == 200 and '"done": true' in chat.text

    # Modelli cloud, scarico, cancellazione e API dell'app: niente.
    for path, body in (("/api/chat", {"model": "big:cloud"}), ("/api/pull", {"model": "x"})):
        assert (await gateway.post(path, headers=auth, json=body)).status_code == 404
    assert (await gateway.get("/providers", headers=auth)).status_code == 404

    # Host tolto: il suo token non vale più.
    await client.delete(f"/node/hosts/{added['hosts'][0]['id']}")
    assert (await gateway.get("/api/tags", headers=auth)).status_code == 401


def test_the_users_own_server_is_not_cloud():
    own = OllamaProvider("http://10.0.0.2:8020", api_key=store.NODE_PREFIX + "x")
    assert own.shared and not own.cloud
    assert OllamaProvider("http://10.0.0.2", api_key="altra-chiave").cloud


async def test_host_connects_and_goes_back(client, monkeypatch):
    from app.api.routes import node
    from app.llm.base import ProviderError

    async def fake(kind, name, url, key, models_url=None):
        if url.endswith(":1"):
            raise ProviderError("giù")
        return []

    monkeypatch.setattr(node, "discover", fake)

    async def same_version(url, token):  # noqa: ANN001, ANN202 — la prova test_updates.py
        pass

    monkeypatch.setattr(node, "_check_version", same_version)
    token = store.NODE_PREFIX + "abc"
    before = (await client.get("/providers")).json()

    async def connect(url: str, given: str = token) -> httpx.Response:
        return await client.put("/node/connect", json={"url": url, "token": given})

    assert (await connect("http://esempio.com:8020")).status_code == 422  # in chiaro da internet
    assert (await connect("http://10.0.0.2:8020", "sbagliato")).status_code == 422
    assert (await connect("http://10.0.0.2:1")).status_code == 502
    assert (await client.get("/providers")).json() == before  # niente è cambiato

    linked = (await connect("http://10.0.0.2:8020/")).json()
    assert linked["role"] == "host" and linked["server_url"] == "http://10.0.0.2:8020"
    assert (await client.put("/node/sharing", json={"enabled": True})).status_code == 409

    # L'host aggiunge i propri provider cloud; il collegamento al server non si tocca da lì.
    rows = {p["slug"]: p for p in (await client.get("/providers")).json()}
    link = rows["ollama"]
    assert link["from_server"]
    path = f"/providers/{link['id']}"
    assert (await client.patch(path, json={"base_url": "http://altrove"})).status_code == 409
    assert (await client.delete(path)).status_code == 409
    leak = {"provider_id": link["id"], "base_url": "http://altrove"}
    assert (await client.post("/providers/discover", json=leak)).status_code == 409
    cloud = {"name": "Gemini", "kind": "openai", "base_url": "https://g.test/v1", "remote": True}
    created = await client.post("/providers", json=cloud)
    assert created.status_code == 201 and not created.json()["from_server"]

    back = (await client.delete("/node/connect")).json()
    assert back["role"] == "server"
    provider = next(p for p in (await client.get("/providers")).json() if p["slug"] == "ollama")
    assert provider["base_url"] == before[0]["base_url"] and not provider["has_key"]
    assert not provider["from_server"]  # di nuovo autonomo: si può modificare
    assert any(p["slug"] == "gemini" for p in (await client.get("/providers")).json())
