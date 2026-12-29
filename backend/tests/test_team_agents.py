"""Agenti fuori dal tavolo, agenti di sistema proposti, agenti generati da una descrizione."""

import json

import httpx

from tests.conftest import FakeProvider, parse_sse
from tests.test_team import plan, text_turn


async def _team(client: httpx.AsyncClient) -> dict:
    team = (await client.post("/teams", json={"name": "Squadra"})).json()
    await client.patch(f"/teams/{team['id']}", json={"coordinator_model": "qwen3:8b"})
    return team


def _agent(team: dict, name: str) -> dict:
    return next(a for a in team["agents"] if a["name"] == name)


async def test_an_agent_off_the_table_is_kept_but_gets_no_tasks(
    client: httpx.AsyncClient, provider: FakeProvider
) -> None:
    """Visto dal vivo: «Togli dal tavolo» eliminava l'agente invece di metterlo da parte."""
    team = await _team(client)
    leo = _agent(team, "Leo")
    out = await client.patch(f"/teams/{team['id']}/agents/{leo['id']}", json={"seated": False})
    assert out.status_code == 200 and out.json()["seated"] is False
    stored = (await client.get(f"/teams/{team['id']}")).json()
    assert _agent(stored, "Leo")["seated"] is False  # c'è ancora
    provider.turns = [plan(("Leo", "Analizza"), ("Max", "Scrivi")), text_turn("Fatto."),
                      text_turn("Riepilogo.")]  # fmt: skip
    events = parse_sse(
        (await client.post(f"/teams/{team['id']}/runs", json={"request": "Fai"})).text
    )
    assert [t["agent"] for t in dict(events)["plan"]["tasks"]] == ["Max"]
    assert "Leo" not in provider.calls[0]["messages"][0].content  # il coordinatore non lo vede
    back = await client.patch(f"/teams/{team['id']}/agents/{leo['id']}", json={"seated": True})
    assert back.json()["seated"] is True


async def test_a_table_with_everyone_off_cannot_run(client: httpx.AsyncClient) -> None:
    team = await _team(client)
    for agent in team["agents"]:
        await client.patch(f"/teams/{team['id']}/agents/{agent['id']}", json={"seated": False})
    response = await client.post(f"/teams/{team['id']}/runs", json={"request": "Fai"})
    assert response.status_code == 422


async def test_missing_system_agents_are_suggested(client: httpx.AsyncClient) -> None:
    team = await _team(client)
    assert (await client.get(f"/teams/{team['id']}/agent-suggestions")).json() == []
    await client.delete(f"/teams/{team['id']}/agents/{_agent(team, 'Ada')['id']}")
    await client.patch(f"/teams/{team['id']}/agents/{_agent(team, 'Leo')['id']}",
                       json={"seated": False})  # fmt: skip
    suggested = (await client.get(f"/teams/{team['id']}/agent-suggestions")).json()
    # Leo è fuori dal tavolo ma c'è: si rimette, non si propone un doppione.
    assert [s["name"] for s in suggested] == ["Ada"]
    assert suggested[0]["section"] == "Design" and suggested[0]["persona"]


async def test_generate_an_agent_from_a_description(
    client: httpx.AsyncClient, provider: FakeProvider
) -> None:
    team = await _team(client)
    section = team["sections"][0]
    provider.turns = [text_turn(json.dumps({
        "name": "Max", "persona": "Controlla nonce ed escape.", "profile": "inesistente",
        "can_edit": False,
    }))]  # fmt: skip
    response = await client.post(
        f"/teams/{team['id']}/agents/generate",
        json={"description": "Esperto di sicurezza WordPress", "section_id": section["id"]},
    )
    assert response.status_code == 200
    agent = response.json()
    assert agent["name"] == "Max 2"  # Max c'è già
    assert agent["profile"] == "general" and agent["persona"] == "Controlla nonce ed escape."
    assert f"sezione «{section['name']}»" in provider.calls[-1]["messages"][0].content
    # Il modello non risponde in JSON: la descrizione diventa la personalità.
    provider.turns = [text_turn("Non so.")]
    url = f"/teams/{team['id']}/agents/generate"
    fallback = (await client.post(url, json={"description": "Scrive i test PHPUnit"})).json()
    assert fallback["name"] == "Nuovo agente" and fallback["persona"] == "Scrive i test PHPUnit"
    # Niente si salva: è una proposta.
    stored = (await client.get(f"/teams/{team['id']}")).json()
    assert len(stored["agents"]) == len(team["agents"])


async def test_specialists_useful_for_the_request_are_suggested(
    client: httpx.AsyncClient,
    tmp_path,
    settings,  # noqa: ANN001
) -> None:
    """Il tavolo di un plugin WordPress nasce con lo specialista WordPress seduto e Dario a
    riposo: per una richiesta di debug si propone di rimettere Dario, non di duplicarlo. Tolto lo
    specialista WordPress dal tavolo, lo si ripropone come bozza."""
    root = tmp_path / "plugin"
    root.mkdir()
    (root / "action.php").write_text(
        "<?php\n/*\nPlugin Name: Prova\n*/\nadd_action('init', 'f');\n"
    )
    settings.workspace_roots = [str(tmp_path)]
    ws = (await client.post("/workspaces", json={"name": "P", "root_path": str(root)})).json()
    team = (await client.post("/teams", json={"name": "Wp", "workspace_id": ws["id"]})).json()
    wordpress = next(a for a in team["agents"] if a["profile"] == "wordpress")
    assert wordpress["seated"] is True
    dario = _agent(team, "Dario")
    assert dario["seated"] is False
    url = f"/teams/{team['id']}/specialist-suggestions"
    request = "Sposta il calcolo del prezzo sul server: c'è un errore nel totale"
    found = (await client.post(url, json={"request": request})).json()
    by_slug = {s["slug"]: s for s in found}
    assert "wordpress" not in by_slug  # è già al tavolo
    assert by_slug["debug"]["agent_id"] == dario["id"]  # c'è già: si rimette
    await client.patch(f"/teams/{team['id']}/agents/{wordpress['id']}", json={"seated": False})
    again = {s["slug"]: s for s in (await client.post(url, json={"request": request})).json()}
    assert again["wordpress"]["agent_id"] == wordpress["id"]  # a riposo: si rimette
    assert (await client.post(url, json={"request": "ciao"})).json() == []  # troppo corta


async def test_the_coordinator_calls_back_a_resting_agent_for_the_request(
    client: httpx.AsyncClient,
    provider: FakeProvider,
    tmp_path,
    settings,  # noqa: ANN001
) -> None:
    """Il tavolo di un progetto nasce con Dario a riposo; se la richiesta parla di un errore il
    coordinatore lo sceglie e Dario torna al tavolo, con una nota nel piano."""
    root = tmp_path / "plugin"
    root.mkdir()
    (root / "action.php").write_text(
        "<?php\n/*\nPlugin Name: Prova\n*/\nadd_action('init', 'f');\n"
    )
    settings.workspace_roots = [str(tmp_path)]
    ws = (await client.post("/workspaces", json={"name": "P", "root_path": str(root)})).json()
    team = (await client.post("/teams", json={"name": "Wp", "workspace_id": ws["id"]})).json()
    assert _agent(team, "Dario")["seated"] is False
    provider.turns = [
        plan(("Dario", "Trova l'errore")),
        text_turn("Trovato."),
        text_turn("Riepilogo."),
    ]
    events = parse_sse(
        (await client.post(f"/teams/{team['id']}/runs", json={"request": "C'è un errore"})).text
    )
    planned = dict(events)["plan"]
    # Dario analizza; una richiesta su un errore arriva anche a chi scrive, e chi scrive è rivisto.
    assert [t["agent"] for t in planned["tasks"]] == ["Dario", "Max", "Vera"]
    text = " ".join(planned["notes"] if isinstance(planned["notes"], list) else [planned["notes"]])
    assert "Tavolo proposto" in text and "richiamo dal riposo: Dario" in text
    stored = (await client.get(f"/teams/{team['id']}")).json()
    assert _agent(stored, "Dario")["seated"] is True


async def test_a_table_adapts_when_the_workspace_changes_and_proposes_when_it_does_not_fit(
    client: httpx.AsyncClient,
    tmp_path,
    settings,  # noqa: ANN001
) -> None:
    """Il tavolo seguiva un progetto WordPress; col progetto Angular lo specialista WordPress
    va a riposo (richiamabile) e ne siede uno Angular. Nessuno viene eliminato."""
    plugin = tmp_path / "plugin"
    plugin.mkdir()
    (plugin / "action.php").write_text("<?php\n/*\nPlugin Name: P\n*/\nadd_action('init', 'f');\n")
    web = tmp_path / "web"
    web.mkdir()
    (web / "package.json").write_text(
        json.dumps({"name": "web", "dependencies": {"@angular/core": "^20.0.0"}})
    )
    settings.workspace_roots = [str(tmp_path)]
    wp = (await client.post("/workspaces", json={"name": "P", "root_path": str(plugin)})).json()
    ng = (await client.post("/workspaces", json={"name": "N", "root_path": str(web)})).json()
    team = (await client.post("/teams", json={"name": "T", "workspace_id": wp["id"]})).json()
    assert _agent(
        team,
        "Bruno"
        if any(a["name"] == "Bruno" for a in team["agents"])
        else next(a["name"] for a in team["agents"] if a["profile"] == "wordpress"),
    )["seated"]
    assert (await client.get(f"/teams/{team['id']}/table-proposal")).json() == []  # già adatto

    moved = (await client.patch(f"/teams/{team['id']}", json={"workspace_id": ng["id"]})).json()
    wordpress = next(a for a in moved["agents"] if a["profile"] == "wordpress")
    assert wordpress["seated"] is False  # a riposo, non eliminato
    assert any(a["profile"] == "angular" and a["seated"] for a in moved["agents"])
    assert (await client.get(f"/teams/{team['id']}/table-proposal")).json() == []

    # Un tavolo vecchio, già collegato: la modifica si propone e si applica con un clic.
    await client.patch(f"/teams/{team['id']}/agents/{wordpress['id']}", json={"seated": True})
    proposal = (await client.get(f"/teams/{team['id']}/table-proposal")).json()
    assert [(c["action"], c["slug"]) for c in proposal] == [("rest", "wordpress")]
    applied = (await client.post(f"/teams/{team['id']}/table-proposal/apply")).json()
    assert next(a for a in applied["agents"] if a["id"] == wordpress["id"])["seated"] is False
