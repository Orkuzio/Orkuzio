import asyncio
import base64
import contextlib
import json
from pathlib import Path

import httpx
import pytest

from app.config import Settings
from app.llm.base import ModelInfo, TextDelta, Usage
from app.llm.registry import ConfiguredProvider
from app.services.team import default_team, parse_plan
from tests.conftest import FakeProvider, parse_sse, tool_turn


def text_turn(text: str) -> list:
    return [TextDelta(text), Usage(10, 5, 50)]


def plan(*tasks: tuple[str, str], notes: str = "piano") -> list:
    body = {"notes": notes, "tasks": [{"agent": a, "instruction": i} for a, i in tasks]}
    return text_turn(f"```json\n{json.dumps(body)}\n```")


def test_parse_plan_valid_unknown_and_fallback() -> None:
    team = default_team("T", None)
    notes, tasks = parse_plan(
        'Ecco il piano: {"notes": "n", "tasks": [{"agent": "ada", "instruction": "disegna"},'
        ' {"agent": "Nessuno", "instruction": "x"}, {"agent": "Max", "instruction": "codifica"}]}',
        team, "richiesta",
    )  # fmt: skip
    assert notes == "n"
    assert [(t.agent.name, t.section.name, t.instruction) for t in tasks] == [
        ("Ada", "Design", "disegna"), ("Max", "Codice", "codifica"),
    ]  # fmt: skip
    # Niente JSON utilizzabile: una sezione dopo l'altra, con la richiesta così com'è.
    notes, tasks = parse_plan("non so", team, "richiesta")
    assert [t.agent.name for t in tasks] == ["Ada", "Leo", "Max", "Dario", "Vera", "Rita"]
    assert all(t.instruction == "richiesta" for t in tasks) and "non valido" in notes


async def test_team_crud(client: httpx.AsyncClient) -> None:
    team = (await client.post("/teams", json={"name": "Squadra"})).json()
    assert [s["name"] for s in team["sections"]] == [
        "Design",
        "Ragionamento",
        "Codice",
        "Debug",
        "Revisione",
        "Ricerca e operazioni",
    ]
    agents = {a["name"]: a for a in team["agents"]}
    assert set(agents) == {"Ada", "Leo", "Max", "Dario", "Vera", "Rita", "Otto"}
    assert agents["Max"]["can_edit"] and agents["Max"]["profile"] == "coding"
    assert agents["Dario"]["profile"] == "debug" and agents["Otto"]["profile"] == "devops"
    tid = team["id"]

    test_section = (await client.post(f"/teams/{tid}/sections",
                                      json={"name": "Test", "color": "rose"})).json()  # fmt: skip
    assert test_section["position"] == 6
    new_agent = await client.post(f"/teams/{tid}/agents", json={
        "section_id": test_section["id"], "name": "Tina", "model": "@ollama/qwen3:8b"})  # fmt: skip
    assert new_agent.status_code == 201, new_agent.text
    duplicate = await client.post(f"/teams/{tid}/agents", json={
        "section_id": test_section["id"], "name": "tina"})  # fmt: skip
    assert duplicate.status_code == 409

    moved = await client.patch(f"/teams/{tid}/agents/{new_agent.json()['id']}",
                               json={"persona": "Scrive test", "can_edit": True})  # fmt: skip
    assert moved.json()["persona"] == "Scrive test" and moved.json()["can_edit"]
    await client.patch(f"/teams/{tid}", json={"name": "Squadra A", "coordinator_model": "qwen3:8b"})

    # Eliminare una sezione toglie anche i suoi agenti.
    await client.delete(f"/teams/{tid}/sections/{test_section['id']}")
    after = (await client.get(f"/teams/{tid}")).json()
    assert after["name"] == "Squadra A" and after["coordinator_model"] == "qwen3:8b"
    assert "Tina" not in {a["name"] for a in after["agents"]} and len(after["sections"]) == 6

    empty = (await client.post("/teams", json={"name": "Vuoto", "with_defaults": False})).json()
    assert empty["sections"] == [] and empty["agents"] == []
    no_agents = await client.post(f"/teams/{empty['id']}/runs", json={"request": "x"})
    assert no_agents.status_code == 422


@pytest.fixture
def project(tmp_path: Path, settings: Settings) -> Path:
    root = tmp_path / "energy"
    (root / "src").mkdir(parents=True)
    (root / "src" / "budget.ts").write_text(
        "export const total = (a: number, b: number) => a - b;\n"
    )
    settings.workspace_roots = [str(tmp_path)]
    return root


async def test_run_with_coordinator_agents_and_summary(
    client: httpx.AsyncClient, provider: FakeProvider, project: Path
) -> None:
    ws = (await client.post("/workspaces", json={"name": "E", "root_path": str(project)})).json()
    team = (await client.post("/teams", json={"name": "Squadra", "workspace_id": ws["id"]})).json()
    provider.turns = [
        plan(("Leo", "Analizza il calcolo del totale"), ("Max", "Correggi il totale")),
        # Leo: legge (strumento in sola lettura) e risponde.
        tool_turn("search", query="total"),
        text_turn("Il totale sottrae invece di sommare."),
        # Max: propone la modifica e risponde.
        tool_turn(
            "propose_edit",
            path="src/budget.ts",
            old_text="a - b",
            new_text="a + b",
            explanation="somma",
        ),  # fmt: skip
        text_turn("Ho proposto la correzione."),
        # Vera: la revisione che il sistema aggiunge dopo chi scrive.
        text_turn("La correzione è giusta.\nESITO: OK"),
        # Sintesi del coordinatore.
        text_turn("Riepilogo: bug trovato e correzione proposta."),
    ]
    response = await client.post(f"/teams/{team['id']}/runs", json={"request": "Sistema il totale"})
    events = parse_sse(response.text)
    names = [n for n, _ in events]
    assert names[:3] == ["run", "phase", "plan"]
    assert names.count("task_start") == 3 and names.count("task_done") == 3
    assert names[-1] == "done" and "summary_token" in names

    plan_event = dict(events)["plan"]
    assert [t["agent"] for t in plan_event["tasks"]] == ["Leo", "Max", "Vera"]
    done = [d for n, d in events if n == "task_done"]
    assert [d["output"] for d in done][:2] == [
        "Il totale sottrae invece di sommare.",
        "Ho proposto la correzione.",
    ]
    inner = [d["event"] for n, d in events if n == "task_event"]
    assert "proposal" in inner and "tool_result" in inner

    # Leo (Ragionamento) ha solo strumenti di lettura; Max anche quelli per proporre modifiche.
    leo_tools = {t["function"]["name"] for t in provider.calls[1]["tools"]}
    max_tools = {t["function"]["name"] for t in provider.calls[3]["tools"]}
    assert "propose_edit" not in leo_tools and "read_file" in leo_tools
    assert "propose_edit" in max_tools
    # Max riceve il lavoro di Leo; il sistema dice chi è.
    max_prompt = provider.calls[3]["messages"][-1].content
    assert "### Leo (Ragionamento)" in max_prompt and "Correggi il totale" in max_prompt
    assert provider.calls[3]["messages"][0].content.startswith("Sei Max")
    # Chi può modificare sa che una modifica solo raccontata non esiste; chi legge no.
    assert "propose_edit o create_file" in max_prompt
    # Ultima riga per chi lavora su un workspace: usare subito gli strumenti (visto dal vivo:
    # senza, mistral-small:24b scriveva un piano invece di chiamarli).
    from app.services.team.prompts import ACT_RULE

    assert max_prompt.rstrip().endswith(ACT_RULE)
    assert "propose_edit o create_file" not in provider.calls[1]["messages"][-1].content
    # La sintesi riceve le modifiche registrate davvero, non il racconto.
    summary = provider.calls[-1]["messages"][-1].content
    assert "Modifiche proposte davvero: src/budget.ts (da approvare)" in summary
    assert "Modifiche ai file da approvare: 1" in summary

    run_id = dict(events)["run"]["run_id"]
    stored = (await client.get(f"/teams/{team['id']}/runs/{run_id}")).json()
    assert stored["status"] == "done" and "Riepilogo: bug trovato" in stored["summary"]
    assert [t["status"] for t in stored["tasks"]] == ["done", "done", "done"]
    assert len(stored["proposals"]) == 1 and stored["proposals"][0]["status"] == "pending"
    max_steps = stored["steps"][stored["tasks"][1]["id"]]
    assert [m["role"] for m in max_steps] == ["assistant", "tool", "assistant"]
    # Il lavoro interno del tavolo non compare tra le conversazioni della chat.
    assert (await client.get("/conversations")).json() == []
    runs = (await client.get(f"/teams/{team['id']}/runs")).json()
    assert [r["request"] for r in runs] == ["Sistema il totale"]


async def test_failing_agent_does_not_stop_the_table(
    client: httpx.AsyncClient, provider: FakeProvider
) -> None:
    team = (await client.post("/teams", json={"name": "Squadra"})).json()
    ada = next(a for a in team["agents"] if a["name"] == "Ada")
    # Modello inesistente per Ada: il suo compito fallisce, gli altri continuano.
    await client.patch(
        f"/teams/{team['id']}/agents/{ada['id']}", json={"model": "@ollama/kimi:cloud"}
    )
    provider.fail_models = {"kimi:cloud": "401 Unauthorized"}
    # Con un budget cloud del giorno il tavolo non chiede il consenso.
    ladder = (await client.get("/settings/auto")).json()["ladder"]
    await client.put(
        "/settings/auto",
        json={"ladder": ladder, "cloud_budget_tokens": 10_000, "monthly_limit_usd": 50},
    )
    provider.turns = [
        plan(("Ada", "Disegna"), ("Leo", "Ragiona")),
        text_turn("Ragionamento fatto."),
        text_turn('{"notes": "basta così", "tasks": []}'),  # ripianificazione dopo l'errore
        text_turn("Sintesi."),
    ]
    events = parse_sse((await client.post(f"/teams/{team['id']}/runs", json={"request": "x"})).text)
    assert "consent_request" not in [n for n, _ in events]
    done = [d for n, d in events if n == "task_done"]
    assert [d["status"] for d in done] == ["error", "done"]
    assert "401" in (done[0]["error"] or done[0]["output"])
    replan = dict(events)["replan"]
    assert (replan["notes"], replan["count"]) == ("basta così", 0)
    assert events[-1][0] == "done"


def test_parse_plan_dependencies() -> None:
    team = default_team("T", None)
    _, tasks = parse_plan(json.dumps({"tasks": [
        {"agent": "Ada", "instruction": "a", "after": []},
        {"agent": "Fantasma", "instruction": "saltato", "after": []},
        {"agent": "Leo", "instruction": "b", "after": []},
        {"agent": "Vera", "instruction": "c", "after": [1, 2, 3, 9]},
        {"agent": "Max", "instruction": "d"},
    ]}), team, "r")  # fmt: skip
    assert [t.agent.name for t in tasks] == ["Ada", "Leo", "Vera", "Max"]
    # Il compito 2 (saltato) e il 9 (inesistente) spariscono; senza "after" aspetta tutti.
    assert [t.depends_on for t in tasks] == [(), (), (0, 1), (0, 1, 2)]


class ConcurrencyProbe:
    """Provider finto che misura quanti compiti lavorano nello stesso momento."""

    def __init__(self, wait_for: int) -> None:
        self.active = 0
        self.max_active = 0
        self.wait_for = wait_for
        self.started = 0
        self.all_started = asyncio.Event()
        self.prompts: list[str] = []

    async def aclose(self) -> None:
        pass

    async def list_models(self) -> list:
        return []

    async def chat_stream(self, model, messages, **kwargs):  # noqa: ANN001, ANN003, ANN201
        self.prompts.append(messages[-1].content)
        self.active += 1
        self.started += 1
        self.max_active = max(self.max_active, self.active)
        if self.started >= self.wait_for:
            self.all_started.set()
        # Se i compiti fossero in sequenza questa attesa scadrebbe: il test se ne accorge.
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self.all_started.wait(), timeout=0.5)
        self.active -= 1
        yield TextDelta(f"lavoro {self.started}")
        yield Usage(1, 1, 1)


async def run_with_consent(client: httpx.AsyncClient, team_id: str, *, allow: bool) -> list:
    """Avvia un lavoro e risponde alla domanda sul cloud appena arriva."""
    from app.services import team as team_service

    run = asyncio.create_task(client.post(f"/teams/{team_id}/runs", json={"request": "x"}))
    for _ in range(200):
        if team_service._consents:  # noqa: SLF001
            break
        await asyncio.sleep(0.01)
    run_id = next(iter(team_service._consents))  # noqa: SLF001
    answer = await client.post(f"/teams/{team_id}/runs/{run_id}/consent", json={"allow": allow})
    assert answer.status_code == 204
    return parse_sse((await run).text)


async def _probe_team(
    client: httpx.AsyncClient, slug: str, remote: bool, probe: ConcurrencyProbe
) -> dict:
    registry = client._transport.app.state.provider  # type: ignore[attr-defined]  # noqa: SLF001
    info = ModelInfo(f"@{slug}/m", slug, ["completion", "tools"], remote=remote)
    await registry.set_configured([
        *registry.configured.values(),
        ConfiguredProvider(slug, slug, remote, probe, [info]),
    ])  # fmt: skip
    team = (await client.post("/teams", json={"name": f"T {slug}"})).json()
    for agent in team["agents"]:
        if agent["name"] in ("Ada", "Leo"):
            await client.patch(f"/teams/{team['id']}/agents/{agent['id']}",
                               json={"model": f"@{slug}/m"})  # fmt: skip
    return team


async def test_cloud_agents_work_in_parallel(
    client: httpx.AsyncClient, provider: FakeProvider
) -> None:
    probe = ConcurrencyProbe(wait_for=2)
    team = await _probe_team(client, "cloud", True, probe)
    provider.turns = [
        text_turn(
            json.dumps(
                {
                    "tasks": [
                        {"agent": "Ada", "instruction": "disegna", "after": []},
                        {"agent": "Leo", "instruction": "ragiona", "after": []},
                        {"agent": "Vera", "instruction": "rivedi", "after": [1, 2]},
                    ]
                }
            )
        ),  # fmt: skip
        text_turn("Revisione fatta."),
        text_turn("Sintesi."),
    ]
    events = await run_with_consent(client, team["id"], allow=True)
    assert dict(events)["consent_request"]["agents"][0]["models"] == ["@cloud/m"]
    assert dict(events)["consent"]["allow"] is True
    assert probe.max_active == 2  # Ada e Leo (cloud) hanno lavorato insieme
    names = [(n, d.get("task_id")) for n, d in events if n in ("task_start", "task_done")]
    starts = [i for i, (n, _) in enumerate(names) if n == "task_start"]
    dones = [i for i, (n, _) in enumerate(names) if n == "task_done"]
    assert starts[1] < dones[0]  # il secondo parte prima che il primo finisca
    # Vera (locale) parte dopo entrambi e riceve il lavoro di tutti e due.
    vera_prompt = provider.calls[1]["messages"][-1].content
    assert "### Ada (Design)" in vera_prompt and "### Leo (Ragionamento)" in vera_prompt
    assert dict(events)["plan"]["tasks"][2]["depends_on"] == [0, 1]
    assert events[-1][0] == "done"


async def test_local_agents_never_overlap(
    client: httpx.AsyncClient, provider: FakeProvider
) -> None:
    probe = ConcurrencyProbe(wait_for=2)
    team = await _probe_team(client, "local2", False, probe)
    provider.turns = [
        text_turn(
            json.dumps(
                {
                    "tasks": [
                        {"agent": "Ada", "instruction": "disegna", "after": []},
                        {"agent": "Leo", "instruction": "ragiona", "after": []},
                    ]
                }
            )
        ),  # fmt: skip
        text_turn("Sintesi."),
    ]
    events = parse_sse((await client.post(f"/teams/{team['id']}/runs", json={"request": "x"})).text)
    assert probe.started == 2 and probe.max_active == 1  # una sola GPU: uno alla volta
    assert [d["status"] for n, d in events if n == "task_done"] == ["done", "done"]


PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
)


async def _upload(client: httpx.AsyncClient, name: str, data: bytes, mime: str) -> str:
    response = await client.post("/attachments", files={"file": (name, data, mime)})
    assert response.status_code == 201, response.text
    return response.json()["id"]


async def test_table_documents_and_request_attachments(
    client: httpx.AsyncClient, provider: FakeProvider
) -> None:
    team = (await client.post("/teams", json={"name": "Squadra"})).json()
    tid = team["id"]
    guide = await _upload(
        client, "linee-guida.md", b"Usa sempre il blu #1E40AF.\n" * 3, "text/markdown"
    )
    assert (
        await client.post(f"/teams/{tid}/documents", json={"attachment_id": guide})
    ).status_code == 201
    docs = (await client.get(f"/teams/{tid}")).json()["documents"]
    assert [d["filename"] for d in docs] == ["linee-guida.md"]
    # Già usato dal tavolo: non si può riusare né qui né in chat.
    assert (
        await client.post(f"/teams/{tid}/documents", json={"attachment_id": guide})
    ).status_code == 404
    chat = await client.post("/chat", json={"content": "x", "attachment_ids": [guide]})
    assert chat.status_code == 404

    brief = await _upload(client, "brief.txt", b"Target: studenti universitari.", "text/plain")
    shot = await _upload(client, "schizzo.png", PNG, "image/png")
    provider.turns = [
        plan(("Ada", "Disegna la home"), ("Leo", "Ragiona sul target")),
        text_turn("Home blu."),
        text_turn("Target chiaro."),
        text_turn("Sintesi."),
    ]
    response = await client.post(
        f"/teams/{tid}/runs", json={"request": "Progetta la home", "attachment_ids": [brief, shot]}
    )
    assert parse_sse(response.text)[-1][0] == "done"

    planning = provider.calls[0]["messages"][-1].content
    assert "[Documento del tavolo: linee-guida.md]" in planning
    assert (
        "[Allegato alla richiesta: brief.txt]" in planning and "schizzo.png (immagine)" in planning
    )
    ada_message = provider.calls[1]["messages"][-1]
    assert "Materiale fornito al tavolo" in ada_message.content
    assert "#1E40AF" in ada_message.content and "studenti universitari" in ada_message.content
    # qwen3:8b (Auto) non vede le immagini: riceve solo il nome, non i dati.
    assert ada_message.images == ()

    run_id = parse_sse(response.text)[0][1]["run_id"]
    stored = (await client.get(f"/teams/{tid}/runs/{run_id}")).json()
    assert [a["filename"] for a in stored["attachments"]] == ["brief.txt", "schizzo.png"]
    reused = await client.post(
        f"/teams/{tid}/runs", json={"request": "x", "attachment_ids": [guide]}
    )
    assert reused.status_code == 404

    assert (await client.delete(f"/teams/{tid}/documents/{guide}")).status_code == 204
    assert (await client.get(f"/teams/{tid}")).json()["documents"] == []


async def test_images_reach_agents_with_vision(
    client: httpx.AsyncClient, provider: FakeProvider
) -> None:
    team = (await client.post("/teams", json={"name": "Squadra"})).json()
    ada = next(a for a in team["agents"] if a["name"] == "Ada")
    await client.patch(
        f"/teams/{team['id']}/agents/{ada['id']}", json={"model": "@ollama/gemma3:12b"}
    )
    shot = await _upload(client, "schizzo.png", PNG, "image/png")
    provider.turns = [
        plan(("Ada", "Guarda lo schizzo")),
        text_turn("Visto."),
        text_turn("Sintesi."),
    ]
    await client.post(f"/teams/{team['id']}/runs", json={"request": "x", "attachment_ids": [shot]})
    ada_call = next(c for c in provider.calls if c["model"] == "gemma3:12b")
    assert len(ada_call["messages"][-1].images) == 1  # gemma3 ha la vision: l'immagine arriva


# --- migliorie del tavolo ---------------------------------------------------------------


def two_step_plan(first: tuple[str, str], second: tuple[str, str]) -> list:
    body = {"tasks": [{"agent": first[0], "instruction": first[1], "after": []},
                      {"agent": second[0], "instruction": second[1], "after": [1]}]}  # fmt: skip
    return text_turn(json.dumps(body))


async def _workspace_team(client: httpx.AsyncClient, project: Path) -> dict:
    ws = (await client.post("/workspaces", json={"name": "E", "root_path": str(project)})).json()
    return (await client.post("/teams", json={"name": "Squadra", "workspace_id": ws["id"]})).json()


def edit_turn(old: str, new: str) -> list:
    return tool_turn("propose_edit", path="src/budget.ts", old_text=old, new_text=new,
                     explanation="fix")  # fmt: skip


async def test_reviewer_sees_proposed_changes_and_asks_for_a_fix(
    client: httpx.AsyncClient, provider: FakeProvider, project: Path
) -> None:
    team = await _workspace_team(client, project)
    provider.turns = [
        two_step_plan(("Max", "Correggi il totale"), ("Vera", "Rivedi la correzione")),
        edit_turn("a - b", "a + b"),
        text_turn("Ho proposto a + b."),
        # Vera legge il file: vede la proposta di Max, non il file su disco.
        tool_turn("read_file", path="src/budget.ts"),
        text_turn("Manca l'arrotondamento.\nESITO: DA CORREGGERE — arrotonda il risultato"),
        # Giro di correzione: Max parte dalla sua proposta.
        edit_turn("a + b", "Math.round(a + b)"),
        text_turn("Ho aggiunto l'arrotondamento."),
        text_turn("Ora va bene.\nESITO: OK"),
        text_turn("Sintesi."),
    ]
    events = parse_sse((await client.post(f"/teams/{team['id']}/runs",
                                          json={"request": "Sistema il totale"})).text)  # fmt: skip
    vera_read = next(d for n, d in events if n == "task_event" and d["event"] == "tool_result"
                     and d["data"]["name"] == "read_file")  # fmt: skip
    assert "a + b" in vera_read["data"]["preview"] and "modifiche proposte" in vera_read[
        "data"]["preview"]  # fmt: skip
    reviews = [d for n, d in events if n == "review"]
    assert [(r["ok"], r["round"]) for r in reviews] == [(False, 0), (True, 1)]
    assert "arrotonda" in reviews[0]["feedback"]
    added = [d["task"] for n, d in events if n == "task_added"]
    assert [(t["agent"], t["round"]) for t in added] == [("Max", 1), ("Vera", 1)]
    fix_prompt = provider.calls[5]["messages"][-1].content
    assert "Correzioni richieste da Vera" in fix_prompt and "arrotonda" in fix_prompt
    assert events[-1][0] == "done"

    # Le due proposte si applicano in ordine: la seconda parte dalla prima.
    run_id = dict(events)["run"]["run_id"]
    proposals = (await client.get(f"/teams/{team['id']}/runs/{run_id}")).json()["proposals"]
    assert len(proposals) == 2
    for proposal in proposals:
        applied = await client.post(f"/proposals/{proposal['id']}/apply")
        assert applied.status_code == 200, applied.text
    assert "Math.round(a + b)" in (project / "src" / "budget.ts").read_text()


async def test_review_rounds_are_limited(
    client: httpx.AsyncClient, provider: FakeProvider, project: Path
) -> None:
    team = await _workspace_team(client, project)
    never = "No.\nESITO: DA CORREGGERE — ancora sbagliato"
    provider.turns = [
        two_step_plan(("Max", "Correggi"), ("Vera", "Rivedi")),
        text_turn("fatto 1"), text_turn(never),
        text_turn("fatto 2"), text_turn(never),
        text_turn("fatto 3"), text_turn(never),
        text_turn("Sintesi."),
    ]  # fmt: skip
    events = parse_sse((await client.post(f"/teams/{team['id']}/runs",
                                          json={"request": "x"})).text)  # fmt: skip
    assert len([1 for n, _ in events if n == "review"]) == 3
    assert len([1 for n, _ in events if n == "task_added"]) == 4  # due giri di correzione
    assert events[-1][0] == "done"


async def test_cloud_denied_keeps_the_table_local(
    client: httpx.AsyncClient, provider: FakeProvider
) -> None:
    probe = ConcurrencyProbe(wait_for=1)
    team = await _probe_team(client, "nuvola", True, probe)
    replan = {
        "notes": "riprova",
        "tasks": [
            {"agent": "Ada", "instruction": "ancora"},
            {"agent": "Leo", "instruction": "al posto di Ada"},
        ],
    }
    provider.turns = [plan(("Ada", "disegna"), ("Vera", "rivedi")), text_turn("Rivisto."),
                      text_turn(json.dumps(replan)), text_turn("Fatto da Leo."),
                      text_turn("Sintesi.")]  # fmt: skip
    events = await run_with_consent(client, team["id"], allow=False)
    done = {d["task_id"]: d for n, d in events if n == "task_done"}
    tasks = dict(events)["plan"]["tasks"]
    assert "cloud non è stato permesso" in done[tasks[0]["id"]]["error"]
    assert done[tasks[1]["id"]]["status"] == "done"
    assert probe.started == 0  # niente è stato inviato al cloud
    # Ripianificando, Ada (solo cloud) non è tra gli agenti proposti né riceve compiti.
    replan_call = next(c for c in provider.calls if "Alcuni compiti" in c["messages"][0].content)
    assert "- Ada" not in replan_call["messages"][0].content
    assert [d["task"]["agent"] for n, d in events if n == "task_added"] == ["Leo"]


async def test_different_local_servers_work_together(
    client: httpx.AsyncClient, provider: FakeProvider
) -> None:
    probe = ConcurrencyProbe(wait_for=2)
    registry = client._transport.app.state.provider  # type: ignore[attr-defined]  # noqa: SLF001
    servers = [ConfiguredProvider(slug, slug, False, probe,
                                  [ModelInfo(f"@{slug}/m", slug, ["completion"])],
                                  "ollama", f"http://{slug}:11434")
               for slug in ("pc", "server")]  # fmt: skip
    await registry.set_configured([*registry.configured.values(), *servers])
    team = (await client.post("/teams", json={"name": "Due"})).json()
    for agent, slug in (("Ada", "pc"), ("Leo", "server")):
        agent_id = next(a["id"] for a in team["agents"] if a["name"] == agent)
        await client.patch(f"/teams/{team['id']}/agents/{agent_id}", json={"model": f"@{slug}/m"})
    provider.turns = [
        text_turn(json.dumps({"tasks": [{"agent": "Ada", "instruction": "a", "after": []},
                                        {"agent": "Leo", "instruction": "b", "after": []}]})),
        text_turn("Sintesi."),
    ]  # fmt: skip
    await client.post(f"/teams/{team['id']}/runs", json={"request": "x"})
    assert probe.max_active == 2  # due server diversi: insieme


async def test_planning_remembers_previous_runs(
    client: httpx.AsyncClient, provider: FakeProvider
) -> None:
    team = (await client.post("/teams", json={"name": "Memoria"})).json()
    provider.turns = [plan(("Leo", "ragiona")), text_turn("ok"),
                      text_turn("Abbiamo scelto PostgreSQL.")]  # fmt: skip
    await client.post(f"/teams/{team['id']}/runs", json={"request": "Che database usiamo?"})
    provider.turns = [plan(("Leo", "continua")), text_turn("ok"), text_turn("fine")]
    await client.post(f"/teams/{team['id']}/runs", json={"request": "E per la cache?"})
    planning = next(c for c in provider.calls[3:] if "coordinatore" in c["messages"][0].content)
    system = planning["messages"][0].content
    assert "Che database usiamo?" in system and "PostgreSQL" in system


async def test_large_documents_reach_agents_as_relevant_passages(
    client: httpx.AsyncClient, provider: FakeProvider
) -> None:
    team = (await client.post("/teams", json={"name": "Docs"})).json()
    filler = "\n\n".join(f"Paragrafo {i} sul meteo e le nuvole di oggi." * 8 for i in range(200))
    doc = filler + "\n\nIl tasso di cambio del salvadanaio è 1 euro = 3 minuti.\n\n" + filler
    upload = await client.post("/attachments", files={"file": ("manuale.md", doc.encode(),
                                                                 "text/markdown")})  # fmt: skip
    await client.post(f"/teams/{team['id']}/documents", json={"attachment_id": upload.json()["id"]})
    provider.turns = [plan(("Leo", "Spiega il tasso di cambio del salvadanaio")),
                      text_turn("ok"), text_turn("fine")]  # fmt: skip
    await client.post(f"/teams/{team['id']}/runs", json={"request": "Come funziona il cambio?"})
    prompt = provider.calls[1]["messages"][-1].content
    assert "passi pertinenti" in prompt and "1 euro = 3 minuti" in prompt
    assert len(prompt) < 30_000  # non tutto il documento


async def test_changes_only_told_are_not_reported_as_changes(
    client: httpx.AsyncClient, provider: FakeProvider, project: Path
) -> None:
    """Visto dal vivo: Max racconta «ho apportato le modifiche» senza chiamare propose_edit, e la
    sintesi invitava ad applicarle. Ora la sintesi sa che non ce ne sono."""
    ws = (await client.post("/workspaces", json={"name": "E", "root_path": str(project)})).json()
    team = (await client.post("/teams", json={"name": "Squadra", "workspace_id": ws["id"]})).json()
    provider.turns = [
        plan(("Max", "Correggi il totale")),
        text_turn("Ho sostituito a - b con a + b in src/budget.ts."),
        text_turn("Riepilogo."),
    ]
    events = parse_sse(
        (await client.post(f"/teams/{team['id']}/runs", json={"request": "Sistema"})).text
    )
    assert [n for n, _ in events][-1] == "done"
    summary = provider.calls[-1]["messages"]
    assert "di' chiaramente che non sono state fatte" in summary[0].content
    assert "Modifiche proposte davvero: nessuna" in summary[-1].content
    assert "Nessuna modifica ai file è in attesa di approvazione" in summary[-1].content
    assert (project / "src" / "budget.ts").read_text().count("a - b") == 1
    run_id = dict(events)["run"]["run_id"]
    stored = (await client.get(f"/teams/{team['id']}/runs/{run_id}")).json()
    assert stored["summary"].startswith("> **Nessuna modifica proposta ai file")


CLAIM = (
    "Fatto.\n\n## Consegna\n- Fatto: corretto\n- File: src/budget.ts\n- Verifiche: nessuna\n"
    "- Da fare: niente"
)


async def test_an_editor_who_only_tells_changes_is_nudged_once(
    client: httpx.AsyncClient, provider: FakeProvider, project: Path
) -> None:
    """La consegna dichiara file ma non c'è nessuna proposta: un richiamo nella stessa
    conversazione, e al secondo giro la modifica arriva davvero."""
    ws = (await client.post("/workspaces", json={"name": "E", "root_path": str(project)})).json()
    team = (await client.post("/teams", json={"name": "Squadra", "workspace_id": ws["id"]})).json()
    provider.turns = [
        plan(("Max", "Correggi il totale")),
        text_turn(CLAIM),  # racconta e basta
        tool_turn(
            "propose_edit",
            path="src/budget.ts",
            old_text="a - b",
            new_text="a + b",
            explanation="somma",
        ),  # fmt: skip
        text_turn(CLAIM),
        text_turn("Riepilogo."),
    ]
    events = parse_sse(
        (await client.post(f"/teams/{team['id']}/runs", json={"request": "Sistema"})).text
    )
    nudge = provider.calls[2]["messages"]
    assert nudge[-1].content.startswith("Non hai chiamato propose_edit")
    assert any(m.content == CLAIM for m in nudge if m.role == "assistant")  # stessa conversazione
    run_id = dict(events)["run"]["run_id"]
    stored = (await client.get(f"/teams/{team['id']}/runs/{run_id}")).json()
    assert [p["path"] for p in stored["proposals"]] == ["src/budget.ts"]
    assert not stored["summary"].startswith(">")


async def test_an_ok_review_of_changes_that_do_not_exist_is_rejected(
    client: httpx.AsyncClient, provider: FakeProvider, project: Path
) -> None:
    """Visto dal vivo: Vera dice OK su modifiche solo raccontate. Decidono i fatti: niente
    proposte = da correggere, e parte un giro di correzioni."""
    ws = (await client.post("/workspaces", json={"name": "E", "root_path": str(project)})).json()
    team = (await client.post("/teams", json={"name": "Squadra", "workspace_id": ws["id"]})).json()
    provider.turns = [
        plan(("Max", "Correggi il totale"), ("Vera", "Rivedi")),
        text_turn(CLAIM),
        text_turn(CLAIM),  # anche dopo il richiamo, niente proposte
        text_turn(CLAIM),  # ... e nei due gradini successivi
        text_turn(CLAIM),
        text_turn("Tutto bene.\nESITO: OK"),
    ]
    events = parse_sse(
        (await client.post(f"/teams/{team['id']}/runs", json={"request": "Sistema"})).text
    )
    reviews = [d for n, d in events if n == "review"]
    assert (
        reviews[0]["ok"] is False and "non ha proposto nessuna modifica" in reviews[0]["feedback"]
    )
    first = next(d for n, d in events if n == "verification")
    assert first["status"] == "rejected"
    assert first["evidence"][0].startswith("nessuna modifica proposta dagli autori")
    assert [n for n, _ in events].count("task_start") > 2  # il giro di correzioni è partito


def test_from_rung_keeps_the_reached_model_and_ignores_unknown_ones() -> None:
    from app.agents.auto import Rung
    from app.services.team.runner import from_rung

    ladder = [Rung("@ollama/qwen3:8b", None, False), Rung("@ollama/qwen3:8b", True, False),
              Rung("@ollama/mistral-small:24b", None, False)]  # fmt: skip
    assert from_rung(ladder, "@ollama/mistral-small:24b") == ladder[2:]
    assert from_rung(ladder, "@ollama/qwen3:8b", think=True) == ladder[1:]
    assert from_rung(ladder, "@ollama/altro") == ladder and from_rung(ladder, None) == ladder


async def test_after_escalating_the_nudge_and_the_next_rounds_stay_on_the_reached_model(
    client: httpx.AsyncClient, provider: FakeProvider, project: Path
) -> None:
    """Visto dal vivo: Auto sale a un modello più capace, ma il richiamo e i giri di correzione
    ripartivano dal primo gradino, cioè dal modello che aveva già fallito."""
    ws = (await client.post("/workspaces", json={"name": "E", "root_path": str(project)})).json()
    team = (await client.post("/teams", json={"name": "Squadra", "workspace_id": ws["id"]})).json()
    await client.patch(f"/teams/{team['id']}", json={"coordinator_model": "qwen3:8b"})
    for agent in team["agents"]:
        model = "auto" if agent["name"] == "Max" else "qwen3:8b"
        await client.patch(f"/teams/{team['id']}/agents/{agent['id']}", json={"model": model})
    await client.put("/settings/auto", json={"ladder": ["qwen3:8b", "llama3.2-vision:latest"]})
    bad = [
        tool_turn("propose_edit", path="src/budget.ts", old_text=f"non c'è {n}", new_text="x")
        for n in range(3)
    ]
    provider.turns = [
        plan(("Max", "Correggi il totale"), ("Vera", "Rivedi")),
        *bad,  # 3 errori di fila: Auto sale
        text_turn(CLAIM),  # il modello più capace racconta: richiamo
        text_turn(CLAIM),
        text_turn("ESITO: OK"),  # OK senza modifiche: non vale, giro di correzioni
        text_turn("Niente da fare."),
        text_turn("Visto."),
        text_turn("Riepilogo."),
    ]
    events = parse_sse(
        (await client.post(f"/teams/{team['id']}/runs", json={"request": "Sistema"})).text
    )
    assert [n for n, _ in events][-1] == "done"
    models = [c["model"] for c in provider.calls]
    assert models[1:4] == ["qwen3:8b"] * 3 and models[4] == "llama3.2-vision:latest"
    nudge = next(c for c in provider.calls
                 if c["messages"][-1].content.startswith("Non hai chiamato"))  # fmt: skip
    assert nudge["model"] == "llama3.2-vision:latest"
    fix = next(c for c in provider.calls if "Correzioni richieste da" in c["messages"][-1].content)
    assert fix["model"] == "llama3.2-vision:latest"


async def test_a_cli_agent_diff_becomes_a_proposal_only_for_who_can_edit(
    client: httpx.AsyncClient, provider: FakeProvider, project: Path
) -> None:
    """Claude Code lavora in sola lettura e scrive le modifiche come diff: per chi può
    modificare il diff diventa una proposta da approvare; per chi non può, resta testo."""
    ws = (await client.post("/workspaces", json={"name": "E", "root_path": str(project)})).json()
    team = (await client.post("/teams", json={"name": "Squadra", "workspace_id": ws["id"]})).json()
    await client.patch(f"/teams/{team['id']}", json={"coordinator_model": "qwen3:8b"})
    for agent in team["agents"]:
        if agent["name"] in ("Leo", "Max"):
            await client.patch(f"/teams/{team['id']}/agents/{agent['id']}",
                               json={"model": "agente-cli"})  # fmt: skip
    diff = (
        "```diff\n--- a/src/budget.ts\n+++ b/src/budget.ts\n@@ -1 +1 @@\n"
        "-export const total = (a: number, b: number) => a - b;\n"
        "+export const total = (a: number, b: number) => a + b;\n```"
    )
    provider.turns = [
        plan(("Leo", "Analizza il totale"), ("Max", "Correggi il totale")),
        text_turn(f"Servirebbe:\n{diff}"),  # Leo non modifica: resta testo
        text_turn(f"Correzione:\n{diff}\n\n" + CLAIM),
        text_turn("Riepilogo."),
    ]
    events = parse_sse(
        (await client.post(f"/teams/{team['id']}/runs", json={"request": "Sistema"})).text
    )
    assert [n for n, _ in events][-1] == "done"
    results = [d["data"] for n, d in events if n == "task_event" and d["event"] == "tool_result"]
    assert [r["name"] for r in results] == ["propose_patch"] and results[0]["ok"]
    run_id = dict(events)["run"]["run_id"]
    stored = (await client.get(f"/teams/{team['id']}/runs/{run_id}")).json()
    [proposal] = stored["proposals"]
    assert proposal["path"] == "src/budget.ts" and proposal["status"] == "pending"
    assert "+export const total = (a: number, b: number) => a + b;" in proposal["diff"]
    assert not any(c["messages"][-1].content.startswith("Non hai chiamato") for c in provider.calls)
    assert "a - b" in (project / "src" / "budget.ts").read_text()  # nulla cambia senza Applica


def test_a_cli_agent_answer_is_not_discarded_for_not_reading_files() -> None:
    """Visto dal vivo: Claude scartato come revisore («senza leggere nessun file») dopo aver
    letto il codice con i suoi strumenti, che qui non si vedono."""
    import asyncio
    from types import SimpleNamespace

    from app.agents.auto import Rung
    from app.services.chat.tools import _answer_check

    cli = Rung("@claude-code/opus", None, True, frozenset({"completion", "agent"}))
    local = Rung("@ollama/qwen3:8b", None, False, frozenset({"completion", "tools"}))
    prepared = SimpleNamespace(
        ladder=[cli, local],
        context=None,
        request="Rivedi il codice di action.php",
        tools=[{"function": {"name": "read_file"}}],
        verify=False,
        idempotency_scope="",
    )
    answer = "In `action.php:522` i meta sono stampati senza escape. ESITO: DA CORREGGERE"
    assert asyncio.run(_answer_check(None, prepared, 0, answer, 0, [])) is None  # type: ignore[arg-type]
    prepared.ladder = [local, cli]
    assert asyncio.run(_answer_check(None, prepared, 0, answer, 0, [])) is not None  # type: ignore[arg-type]


CLAIMED_TESTS = (
    "Corretto.\n\n## Consegna\n- Fatto: somma\n- File: src/budget.ts\n"
    "- Verifiche: Testato il calcolo, tutti i test passano\n- Da fare: niente"
)


async def test_claimed_checks_without_commands_and_a_rejection_shape_the_next_round_and_summary(
    client: httpx.AsyncClient, provider: FakeProvider, project: Path
) -> None:
    """Visto dal vivo: Max dichiara «testato» senza aver eseguito niente, Vera boccia tre volte
    sempre lo stesso modello, la sintesi elenca come «verificate» cose che la revisione
    smentisce."""
    ws = (await client.post("/workspaces", json={"name": "E", "root_path": str(project)})).json()
    team = (await client.post("/teams", json={"name": "Squadra", "workspace_id": ws["id"]})).json()
    await client.patch(f"/teams/{team['id']}", json={"coordinator_model": "qwen3:8b"})
    for agent in team["agents"]:
        model = "auto" if agent["name"] == "Max" else "qwen3:8b"
        await client.patch(f"/teams/{team['id']}/agents/{agent['id']}", json={"model": model})
    await client.put("/settings/auto", json={"ladder": ["qwen3:8b", "llama3.2-vision:latest"]})
    edit = tool_turn("propose_edit", path="src/budget.ts", old_text="a - b", new_text="a + b")
    provider.turns = [
        plan(("Max", "Correggi il totale"), ("Vera", "Rivedi")),
        edit, text_turn(CLAIMED_TESTS),  # Max, giro 1, con qwen3:8b
        text_turn(CLAIMED_TESTS),  # dopo il richiamo «esegui le verifiche» ripete e basta
        text_turn("Il totale è sbagliato in src/budget.ts:1.\nESITO: DA CORREGGERE — usa a + b"),
        text_turn("Rifatto.\n\n## Consegna\n- Fatto: x\n- File: nessuno\n- Verifiche: nessuna\n"
                  "- Da fare: niente"),  # Max, giro 2: deve partire dal gradino più forte
        text_turn("ESITO: DA CORREGGERE — ancora sbagliato"),
        text_turn("Riepilogo: tutto verificato."),
    ]  # fmt: skip
    events = parse_sse(
        (await client.post(f"/teams/{team['id']}/runs", json={"request": "Sistema"})).text
    )
    run_id = dict(events)["run"]["run_id"]
    stored = (await client.get(f"/teams/{team['id']}/runs/{run_id}")).json()
    assert any(c["messages"][-1].content.startswith("Nella consegna dichiari delle verifiche")
               for c in provider.calls)  # fmt: skip
    first_max = stored["tasks"][0]
    assert first_max["handoff"]["checks"].startswith("dichiarate ma non eseguite («Testato")
    fix = next(c for c in provider.calls if "Correzioni richieste da" in c["messages"][-1].content)
    assert fix["model"] == "llama3.2-vision:latest"  # bocciato: il gradino più forte
    assert "Verifiche: dichiarate ma non eseguite" in fix["messages"][-1].content
    summary = stored["summary"]
    assert summary.startswith("> **Esito della revisione: da correggere**")
    assert "> Da correggere (Vera): ancora sbagliato" in summary
    assert "> Modifiche proposte: 1 — src/budget.ts (da approvare)" in summary
    assert "> Verifiche dichiarate ma non eseguite: Max" in summary
    coordinator = provider.calls[-1]["messages"]
    assert "Il giudizio della revisione finale vale più del racconto" in coordinator[0].content
    assert "Revisione finale di Vera: DA CORREGGERE — ancora sbagliato" in coordinator[-1].content


async def test_invented_files_and_checks_are_called_out_and_the_summary_sees_the_real_diff(
    client: httpx.AsyncClient, provider: FakeProvider, project: Path
) -> None:
    """Visto dal vivo: consegna con file inesistenti, revisione «validata con php -l» senza
    nessun comando, sintesi che descrive modifiche mai scritte."""
    ws = (await client.post("/workspaces", json={"name": "E", "root_path": str(project)})).json()
    team = (await client.post("/teams", json={"name": "Squadra", "workspace_id": ws["id"]})).json()
    provider.turns = [
        plan(("Max", "Correggi il totale"), ("Vera", "Rivedi")),
        tool_turn("propose_edit", path="src/budget.ts", old_text="a - b", new_text="a + b"),
        text_turn("Fatto.\n\n## Consegna\n- Fatto: somma\n- File: src/budget.ts, views/form.php\n"
                  "- Verifiche: nessuna\n- Da fare: niente"),
        text_turn("I file sono stati validati con php -l, nessun errore.\nESITO: OK"),
        text_turn("Riepilogo."),
    ]  # fmt: skip
    events = parse_sse(
        (await client.post(f"/teams/{team['id']}/runs", json={"request": "Sistema"})).text
    )
    run_id = dict(events)["run"]["run_id"]
    stored = (await client.get(f"/teams/{team['id']}/runs/{run_id}")).json()
    assert stored["tasks"][0]["handoff"]["missing_files"] == ["views/form.php"]
    vera_prompt = next(c for c in provider.calls if "Da rivedere (solo fatti" in
                       c["messages"][-1].content)["messages"][-1].content  # fmt: skip
    assert "(non esistono: views/form.php)" in vera_prompt
    [checked] = [d for n, d in events if n == "verification"]
    assert checked["evidence"][0].startswith("la revisione cita verifiche mai eseguite")
    summary = stored["summary"]
    assert "> Attenzione: la revisione cita verifiche che nessuno ha eseguito." in summary
    assert "> File citati che non esistono: Max (views/form.php)." in summary
    coordinator = provider.calls[-1]["messages"][-1].content
    assert "Estratto dei diff (fatti: descrivi questi)" in coordinator
    assert "+export const total = (a: number, b: number) => a + b;" in coordinator


async def test_team_memory_warns_when_no_proposal_was_applied(
    client: httpx.AsyncClient, provider: FakeProvider, project: Path, sessionmaker
) -> None:
    import uuid

    from sqlalchemy import update

    from app.db.models import EditProposal
    from app.services.team.material import NOT_APPLIED, team_memory

    ws = (await client.post("/workspaces", json={"name": "E", "root_path": str(project)})).json()
    team = (await client.post("/teams", json={"name": "Squadra", "workspace_id": ws["id"]})).json()
    provider.turns = [
        plan(("Max", "Correggi il totale")),
        tool_turn("propose_edit", path="src/budget.ts", old_text="a - b", new_text="a + b",
                  explanation="somma"),
        text_turn("Ho proposto la correzione."),
        text_turn("Riepilogo: correzione proposta."),
    ]  # fmt: skip
    await client.post(f"/teams/{team['id']}/runs", json={"request": "Sistema il totale"})
    team_id = uuid.UUID(team["id"])
    async with sessionmaker() as session:
        assert NOT_APPLIED in await team_memory(session, team_id)  # proposta ancora da approvare
        await session.execute(update(EditProposal).values(status="applied"))
        await session.commit()
        memory = await team_memory(session, team_id)
        assert NOT_APPLIED not in memory and "SONO state applicate ai file (1 su 1)" in memory
        assert "Modifiche proposte:" not in memory  # direbbe ancora «da approvare»


def test_a_project_table_seats_the_essentials_and_the_stack_specialist() -> None:
    from app.services.team.setup import default_team

    full = default_team("Tutti", None)
    assert all(a.seated for a in full.agents) and len(full.agents) == 7

    team = default_team("Angular", None, ["Angular", "TypeScript"])
    seated = {a.name: a.profile for a in team.agents if a.seated}
    assert {"Leo", "Max", "Vera"} <= set(seated)
    assert len(seated) == 4  # i tre essenziali e lo specialista Angular
    assert "angular" in seated.values()
    resting = {a.name for a in team.agents if not a.seated}
    assert resting == {"Ada", "Dario", "Rita", "Otto"}

    unknown = default_team("Senza stack", None, [])
    assert {a.name for a in unknown.agents if a.seated} == {"Leo", "Max", "Vera"}


def test_a_reviewer_is_warned_when_documentation_changed_without_being_asked() -> None:
    from app.services.team.prompts import EDIT_RULE, docs_warning
    from app.services.team.review import REVIEW_RULE

    produced = ["--- README.md (modifica, pending)\n- da 7 giorni\n+ oltre 7 giorni",
                "--- src/pricing.ts (modifica, pending)\n..."]  # fmt: skip
    warning = docs_warning("Chi resta 7 giorni non ha lo sconto.", produced)
    assert "README.md" in warning and "pricing.ts" not in warning
    assert docs_warning("Aggiorna il README con le nuove regole", produced) == ""
    assert docs_warning("Correggi il bug", ["--- src/a.ts (modifica, pending)\n"]) == ""
    assert "solo ciò che la richiesta chiede" in EDIT_RULE and "documentazione" in EDIT_RULE
    assert "ambito" in REVIEW_RULE


def test_a_reviewer_without_commands_is_not_asked_for_executed_tests() -> None:
    from types import SimpleNamespace

    from app.services.team.planning import PlannedTask
    from app.services.team.prompts import task_prompt

    def prompt(profile: str) -> str:
        agent = SimpleNamespace(profile=profile, can_edit=False)
        task = PlannedTask(agent, SimpleNamespace(id=1), "Rivedi", (0,))  # type: ignore[arg-type]
        return task_prompt("Correggi lo sconto", task, [], review=True)

    assert "Non puoi eseguire comandi" in prompt("general")
    assert "lancia tu i test" in prompt("coding")
    for text in (prompt("general"), prompt("coding")):
        assert "non è un motivo" in text.lower() and "ambito" in text


async def test_a_task_that_has_read_a_lot_is_asked_to_close(
    client: httpx.AsyncClient,
    provider: FakeProvider,
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Benchmark del 16 dicembre: bonsai-2:27b esplorava fino a 250.000 token letti. Oltre il
    tetto del compito trova sempre cose nuove, ma gli si chiede comunque di chiudere."""
    from app.config import get_settings

    monkeypatch.setenv("AIORCH_TEAM_TASK_READ_TOKENS", "25")
    get_settings.cache_clear()
    ws = (await client.post("/workspaces", json={"name": "E", "root_path": str(project)})).json()
    team = (await client.post("/teams", json={"name": "Squadra", "workspace_id": ws["id"]})).json()
    provider.turns = [
        plan(("Dario", "Trova dove si calcola il totale")),
        tool_turn("list_dir", path="."),  # 10 token letti
        tool_turn("list_dir", path="src"),  # 20: ancora sotto il tetto
        tool_turn("read_file", path="src/budget.ts"),  # 30: oltre, richiamo a chiudere
        text_turn("Il totale è in src/budget.ts."),
        text_turn("Riepilogo."),
    ]
    events = parse_sse(
        (await client.post(f"/teams/{team['id']}/runs", json={"request": "Dov'è il totale?"})).text
    )
    assert [n for n, _ in events][-1] == "done"
    notices = [d["data"]["text"] for n, d in events if n == "task_event" and d["event"] == "notice"]
    assert any(t.startswith("Letti già 30 token") for t in notices)
    closing = provider.calls[4]
    assert not {t["function"]["name"] for t in closing["tools"] or []} & {"read_file", "list_dir"}
