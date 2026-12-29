"""Aggiornamenti: cosa si propone, quando si chiede a GitHub e versioni di server e host."""

import httpx
import pytest

from app.config import get_settings
from app.db.models import Team, TeamRun
from app.services import updates
from app.sharing import store
from app.sharing.gateway import create_gateway
from tests.test_node_sharing import Registry, _ollama

RELEASE = {"tag_name": "v9.1.0", "body": "Novità", "html_url": "https://github.com/x/y"}


@pytest.fixture
def github(monkeypatch: pytest.MonkeyPatch):
    """GitHub finto: `answers` è la prossima risposta, `asked` le richieste arrivate."""
    asked: list[httpx.Request] = []
    state = {"status": 200, "json": RELEASE}

    def handler(request: httpx.Request) -> httpx.Response:
        asked.append(request)
        return httpx.Response(int(state["status"]), json=state["json"])  # type: ignore[arg-type]

    ask = updates._ask
    monkeypatch.setattr(updates, "_latest", None)
    monkeypatch.setattr(updates, "_ask", lambda _t=None: ask(httpx.MockTransport(handler)))
    return state, asked


@pytest.mark.parametrize(
    ("latest", "current", "expected"),
    [
        ("0.10.0", "0.9.9", True),
        ("v0.4.0", "0.4.0", False),
        ("0.3.9", "0.4.0", False),
        ("0.5.0-beta", "0.4.0", False),
        (None, "0.4.0", False),
        ("0.5.0", None, False),
    ],
)
def test_only_a_newer_stable_version_is_offered(
    latest: str | None, current: str | None, expected: bool
) -> None:
    assert updates.newer(latest, current) is expected


async def test_a_new_version_is_found_once_and_nothing_personal_is_sent(client, github) -> None:
    _, asked = github
    first = (await client.get("/updates")).json()
    assert first["available"] and first["latest"] == "9.1.0" and first["notes"] == "Novità"
    await client.get("/updates")
    assert len(asked) == 1  # la risposta vale 12 ore
    assert asked[0].url.path == f"/repos/{get_settings().update_repo}/releases/latest"
    assert asked[0].headers["user-agent"] == "ORKUZIO" and "authorization" not in asked[0].headers
    await client.post("/updates/check")
    assert len(asked) == 2


async def test_switched_off_it_never_asks_unless_you_press(client, github) -> None:
    _, asked = github
    off = (await client.put("/updates", json={"check": False})).json()
    assert off["check"] is False and not off["available"]
    await client.get("/updates")
    assert not asked
    assert (await client.post("/updates/check")).json()["available"]
    assert len(asked) == 1


async def test_no_release_yet_and_github_down(client, github) -> None:
    state, _ = github
    state.update(status=404, json={})
    empty = (await client.get("/updates")).json()
    assert not empty["available"] and empty["error"] is None
    state.update(status=500)
    down = (await client.post("/updates/check")).json()
    assert not down["available"] and "GitHub non risponde" in down["error"]


async def test_running_work_is_counted(client, github, sessionmaker) -> None:
    async with sessionmaker() as session:
        team = Team(name="t")
        session.add(team)
        await session.flush()
        for status in ("running", "pending", "done"):
            session.add(TeamRun(team_id=team.id, request="x", status=status))
        await session.commit()
    assert (await client.get("/updates")).json()["busy"] == 2


async def test_server_refuses_a_host_it_cannot_understand(client, sessionmaker) -> None:
    app = create_gateway(sessionmaker, Registry(), httpx.MockTransport(_ollama))  # type: ignore[arg-type]
    gateway = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://server")
    token = (await client.post("/node/hosts", json={"name": "portatile"})).json()["token"]
    await client.put("/node/sharing", json={"enabled": True})
    auth = {"Authorization": f"Bearer {token}"}

    async def tags(protocol: str | None) -> httpx.Response:
        extra = {store.PROTOCOL_HEADER: protocol} if protocol else {}
        return await gateway.get("/api/tags", headers=auth | extra)

    assert (await tags(None)).status_code == 200  # versioni fino alla 0.3.1
    assert (await tags(str(store.PROTOCOL))).status_code == 200
    newer = await tags(str(store.PROTOCOL + 1))
    assert newer.status_code == 426 and "sul server" in newer.json()["detail"]
    assert "sull'host" in (await tags("0")).json()["detail"]
    # La versione si può chiedere sempre, ma solo con il token.
    shown = await gateway.get("/orkuzio/version", headers=auth | {store.PROTOCOL_HEADER: "99"})
    assert shown.json()["protocol"] == store.PROTOCOL
    assert (await gateway.get("/orkuzio/version")).status_code == 401


async def test_host_says_which_computer_to_update(client, monkeypatch) -> None:
    from app.api.routes import node

    answer: dict[str, object] = {}

    class Fake(httpx.AsyncClient):
        def __init__(self, **_: object) -> None:
            super().__init__(
                transport=httpx.MockTransport(lambda _r: httpx.Response(200, json=answer))
            )

    async def discover(*_: object, **__: object) -> list[object]:
        return []

    monkeypatch.setattr(node.httpx, "AsyncClient", Fake)
    monkeypatch.setattr(node, "discover", discover)
    body = {"url": "http://10.0.0.2:8020", "token": store.NODE_PREFIX + "x"}
    for protocol, where in ((store.PROTOCOL + 1, "su questo computer"), (0, "sul server")):
        answer["protocol"] = protocol
        refused = await node_connect(client, body)
        assert refused.status_code == 409 and where in refused.json()["detail"]
    answer["protocol"] = store.PROTOCOL
    assert (await node_connect(client, body)).json()["role"] == "host"


async def node_connect(client: httpx.AsyncClient, body: dict[str, str]) -> httpx.Response:
    return await client.put("/node/connect", json=body)
