import httpx

from app.config import Settings
from app.security import auth

PROXY = {auth.PROXY_HEADER: "1"}


def test_password_hashing() -> None:
    stored = auth.hash_password("cavallo-batteria")
    assert stored.startswith("pbkdf2_sha256$") and "cavallo" not in stored
    assert auth.verify_password("cavallo-batteria", stored)
    assert not auth.verify_password("cavallo", stored)
    assert not auth.verify_password("x", "rotto")


async def test_without_password_everything_is_open(client: httpx.AsyncClient) -> None:
    assert (await client.get("/auth/status")).json() == {"enabled": False, "authenticated": True}
    assert (await client.get("/workspaces", headers=PROXY)).status_code == 200


async def test_login_protects_the_browser_but_not_local_clients(
    client: httpx.AsyncClient, settings: Settings
) -> None:
    created = await client.put("/auth/password", json={"new_password": "segreta-123"})
    assert created.json() == {"enabled": True, "authenticated": True}
    client.cookies.clear()  # un altro dispositivo, senza sessione

    blocked = await client.get("/workspaces", headers=PROXY)
    assert blocked.status_code == 401 and blocked.json()["detail"] == "Accesso richiesto"
    assert (await client.get("/auth/status", headers=PROXY)).json()["authenticated"] is False
    assert (await client.post("/auth/login", json={"password": "no"})).status_code == 401
    ok = await client.post("/auth/login", json={"password": "segreta-123"}, headers=PROXY)
    assert ok.status_code == 200 and auth.COOKIE in ok.cookies
    assert (await client.get("/workspaces", headers=PROXY)).status_code == 200

    # Un client locale con il token statico (MCP, script) non ha bisogno della sessione.
    client.cookies.clear()
    settings.api_token = "statico"
    local = await client.get("/workspaces", headers={"Authorization": "Bearer statico"})
    assert local.status_code == 200
    via_proxy = await client.get(
        "/workspaces", headers={"Authorization": "Bearer statico", **PROXY}
    )
    assert via_proxy.status_code == 401  # dal browser serve comunque l'accesso
    settings.api_token = ""


async def test_changing_the_password_closes_old_sessions(client: httpx.AsyncClient) -> None:
    await client.put("/auth/password", json={"new_password": "prima-123"})
    old = client.cookies.get(auth.COOKIE)
    wrong = await client.put(
        "/auth/password", json={"new_password": "dopo-1234", "current_password": "sbagliata"}
    )
    assert wrong.status_code == 401
    await client.put(
        "/auth/password", json={"new_password": "dopo-1234", "current_password": "prima-123"}
    )
    client.cookies.clear()
    client.cookies.set(auth.COOKIE, old or "")
    assert (await client.get("/workspaces", headers=PROXY)).status_code == 401

    await client.post("/auth/login", json={"password": "dopo-1234"})
    disabled = await client.request(
        "DELETE", "/auth/password", json={"current_password": "dopo-1234"}
    )
    assert disabled.json() == {"enabled": False, "authenticated": True}
    client.cookies.clear()
    assert (await client.get("/workspaces", headers=PROXY)).status_code == 200


async def test_login_is_throttled(client: httpx.AsyncClient) -> None:
    await client.put("/auth/password", json={"new_password": "segreta-123"})
    for _ in range(auth.MAX_FAILURES_PER_MINUTE):
        await client.post("/auth/login", json={"password": "a caso"})
    blocked = await client.post("/auth/login", json={"password": "segreta-123"})
    assert blocked.status_code == 429
    auth.throttle.failures.clear()
