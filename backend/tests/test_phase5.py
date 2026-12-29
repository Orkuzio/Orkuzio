import asyncio
import json
from pathlib import Path

import httpx
import pytest

from app.config import Settings
from app.llm.base import TextDelta, Usage
from app.runtime import capabilities
from app.services.team import default_team, roster
from app.tools import commands, extra_tools
from tests.conftest import FakeProvider, parse_sse, tool_turn


def test_allowlist_matching() -> None:
    allow = ["npm test", "uv run pytest", "git diff", "npm run *"]
    assert commands.allowed(["npm", "test", "--", "budget"], allow) == "npm test"
    assert commands.allowed(["npm", "run", "lint"], allow) == "npm run *"
    assert commands.allowed(["git", "push"], allow) is None
    assert commands.allowed(["npm"], allow) is None
    assert commands.parse_command("npm test -- 'a b'") == ["npm", "test", "--", "a b"]
    with pytest.raises(ValueError):
        commands.parse_command("")


def tools_for(profile: str, *, can_edit: bool, in_workspace: bool, web_enabled: bool) -> list:
    return capabilities.tools_for(capabilities.resolve(
        mode="agent", profile=profile, can_edit=can_edit, workspace=in_workspace,
        web_enabled=web_enabled,
    ))  # fmt: skip


def test_profiles_choose_tools() -> None:
    names = lambda tools: {t.name for t in tools}  # noqa: E731
    general = names(tools_for("general", can_edit=False, in_workspace=True, web_enabled=True))
    assert "propose_edit" not in general and "run_command" not in general
    assert "add_task" in general and "web_search" not in general
    coding = names(tools_for("coding", can_edit=False, in_workspace=True, web_enabled=False))
    assert {"propose_edit", "run_command", "read_file"} <= coding
    debug = names(tools_for("debug", can_edit=False, in_workspace=True, web_enabled=False))
    assert "run_command" in debug and "propose_edit" not in debug
    research = names(tools_for("research", can_edit=False, in_workspace=False, web_enabled=True))
    assert research == {"web_search", "fetch_url"}
    assert tools_for("research", can_edit=False, in_workspace=False, web_enabled=False) == []
    text = roster(default_team("T", None))
    assert "Dario [profilo Debug]" in text and "può lanciare test" in text
    assert "Rita [profilo Research]" in text and "può cercare sul web" in text


def test_fetch_url_refuses_private_addresses() -> None:
    for url in (
        "http://127.0.0.1:8010/health",
        "http://localhost/",
        "http://192.168.1.1/",
        "http://169.254.169.254/latest",
        "file:///etc/passwd",
        "ftp://example.com",
    ):
        assert not extra_tools.public_host(url), url


@pytest.fixture
def project(tmp_path: Path, settings: Settings) -> Path:
    root = tmp_path / "progetto"
    root.mkdir()
    (root / "main.py").write_text("print('ciao dal progetto')\n")
    settings.workspace_roots = [str(tmp_path)]
    return root


async def _workspace(client: httpx.AsyncClient, root: Path) -> str:
    return (
        await client.post("/workspaces", json={"name": root.name, "root_path": str(root)})
    ).json()["id"]


async def _allow_python(client: httpx.AsyncClient, auto_approve: bool = False) -> None:
    await client.put(
        "/settings/commands", json={"allowlist": ["python3 main.py"], "auto_approve": auto_approve}
    )


async def _wait_pending() -> str:
    for _ in range(200):
        if commands.broker._pending:  # noqa: SLF001
            return str(next(iter(commands.broker._pending)))  # noqa: SLF001
        await asyncio.sleep(0.01)
    raise AssertionError("nessun comando in attesa")


async def test_command_runs_only_after_approval(
    client: httpx.AsyncClient, provider: FakeProvider, project: Path
) -> None:
    ws = await _workspace(client, project)
    await _allow_python(client)
    provider.turns = [
        tool_turn("run_command", command="python3 main.py", reason="provo"),
        [TextDelta("Eseguito."), Usage(1, 1, 1)],
    ]
    chat = asyncio.create_task(
        client.post(
            "/chat",
            json={"workspace_id": ws, "model": "qwen3:8b", "content": "lancia il programma"},
        )
    )
    command_id = await _wait_pending()
    assert (
        await client.post(f"/commands/{command_id}/decide", json={"approve": True})
    ).status_code == 204
    events = parse_sse((await chat).text, with_usage=True)
    names = [n for n, _ in events]
    assert names.index("command_request") < names.index("command_started")
    request = dict(events)["command_request"]
    assert request["command"] == "python3 main.py" and request["call_id"] == "call_run_command"
    result = next(d for n, d in events if n == "tool_result")
    assert result["ok"] and "ciao dal progetto" in result["preview"]
    assert result["display"]["exit_code"] == 0
    usage = [d for n, d in events if n == "step_usage"]
    assert usage[0]["tools"] == ["run_command"] and usage[0]["tokens_in"] == 10
    runs = (await client.get("/commands", params={"workspace_id": ws})).json()
    assert runs[0]["status"] == "done" and "ciao dal progetto" in runs[0]["output"]


async def test_rejected_and_not_allowed_commands_do_not_run(
    client: httpx.AsyncClient, provider: FakeProvider, project: Path
) -> None:
    ws = await _workspace(client, project)
    await _allow_python(client)
    provider.turns = [
        tool_turn("run_command", command="python3 main.py"),
        [TextDelta("Ok."), Usage(1, 1, 1)],
        tool_turn("run_command", command="rm -rf /tmp/x"),
        [TextDelta("Ok."), Usage(1, 1, 1)],
    ]
    chat = asyncio.create_task(
        client.post("/chat", json={"workspace_id": ws, "model": "qwen3:8b", "content": "lancia"})
    )
    await client.post(f"/commands/{await _wait_pending()}/decide", json={"approve": False})
    result = next(d for n, d in parse_sse((await chat).text) if n == "tool_result")
    assert not result["ok"] and "non ha approvato" in result["preview"]

    events = parse_sse(
        (
            await client.post(
                "/chat", json={"workspace_id": ws, "model": "qwen3:8b", "content": "cancella"}
            )
        ).text
    )
    refused = next(d for n, d in events if n == "tool_result")
    assert not refused["ok"] and "non ammesso" in refused["preview"]
    assert "command_request" not in [n for n, _ in events]
    statuses = [r["status"] for r in (await client.get("/commands")).json()]
    assert statuses == ["rejected"]  # il comando non ammesso non è nemmeno registrato


async def test_auto_approve_runs_allowed_commands(
    client: httpx.AsyncClient, provider: FakeProvider, project: Path
) -> None:
    ws = await _workspace(client, project)
    await _allow_python(client, auto_approve=True)
    provider.turns = [
        tool_turn("run_command", command="python3 main.py"),
        [TextDelta("Ok."), Usage(1, 1, 1)],
    ]
    events = parse_sse(
        (
            await client.post(
                "/chat", json={"workspace_id": ws, "model": "qwen3:8b", "content": "lancia"}
            )
        ).text
    )
    assert "command_request" not in [n for n, _ in events]
    assert next(d for n, d in events if n == "tool_result")["ok"]


async def test_tasks_are_remembered_across_conversations(
    client: httpx.AsyncClient, provider: FakeProvider, project: Path
) -> None:
    ws = await _workspace(client, project)
    provider.turns = [
        tool_turn(
            "add_task", title="Aggiungere i test del modulo Budget", detail="manca il caso con IVA"
        ),
        [TextDelta("Annotato."), Usage(1, 1, 1)],
    ]
    await client.post("/chat", json={"workspace_id": ws, "model": "qwen3:8b", "content": "x"})
    tasks = (await client.get("/tasks", params={"workspace_id": ws})).json()
    assert [t["title"] for t in tasks] == ["Aggiungere i test del modulo Budget"]
    assert tasks[0]["source"] == "agent"

    events = parse_sse(
        (
            await client.post(
                "/chat",
                json={"workspace_id": ws, "model": "qwen3:8b", "content": "cosa resta da fare?"},
            )
        ).text
    )
    system = provider.calls[-1]["messages"][0].content
    assert "Attività ancora aperte" in system and "test del modulo Budget" in system
    assert dict(events)["context"]["tasks"][0]["title"].startswith("Aggiungere")

    provider.turns = [
        tool_turn("complete_task", task_id="modulo Budget"),
        [TextDelta("Fatto."), Usage(1, 1, 1)],
    ]
    await client.post("/chat", json={"workspace_id": ws, "model": "qwen3:8b", "content": "ok"})
    assert (await client.get("/tasks", params={"workspace_id": ws})).json() == []

    created = (await client.post("/tasks", json={"title": "Comprare il dominio"})).json()
    patched = (await client.patch(f"/tasks/{created['id']}", json={"status": "done"})).json()
    assert patched["status"] == "done"
    assert (await client.delete(f"/tasks/{created['id']}")).status_code == 204


async def test_research_agent_searches_the_web(
    client: httpx.AsyncClient, provider: FakeProvider, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def fake_search(settings: dict, query: str, k: int = 6) -> list[dict[str, str]]:
        assert settings["provider"] == "brave" and query == "expo sdk 56"
        return [
            {
                "title": "Expo SDK 56",
                "url": "https://expo.dev/changelog/sdk-56",
                "snippet": "Novità della versione",
            }
        ]

    monkeypatch.setattr(extra_tools, "search_web", fake_search)
    saved = await client.put("/settings/web", json={"provider": "brave", "api_key": "BSA-test"})
    assert saved.json() == {"provider": "brave", "url": "", "has_key": True}
    team = (await client.post("/teams", json={"name": "Ricerca"})).json()
    provider.turns = [
        [
            TextDelta(
                json.dumps({"tasks": [{"agent": "Rita", "instruction": "cerca", "after": []}]})
            ),
            Usage(1, 1, 1),
        ],
        tool_turn("web_search", query="expo sdk 56"),
        [TextDelta("Fonte: https://expo.dev/changelog/sdk-56"), Usage(1, 1, 1)],
        [TextDelta("Sintesi."), Usage(1, 1, 1)],
    ]
    events = parse_sse(
        (
            await client.post(f"/teams/{team['id']}/runs", json={"request": "Novità di Expo 56?"})
        ).text
    )
    rita_tools = {t["function"]["name"] for t in provider.calls[1]["tools"]}
    assert rita_tools == {"web_search", "fetch_url"}
    assert "Profilo Research" in provider.calls[1]["messages"][0].content
    inner = [d["data"] for n, d in events if n == "task_event" and d["event"] == "tool_result"]
    assert "expo.dev/changelog/sdk-56" in inner[0]["preview"]


async def test_reviewer_sees_real_command_results(
    client: httpx.AsyncClient, provider: FakeProvider, project: Path
) -> None:
    (project / "fail.py").write_text("import sys\nprint('test falliti')\nsys.exit(3)\n")
    ws = await _workspace(client, project)
    await client.put(
        "/settings/commands", json={"allowlist": ["python3 fail.py"], "auto_approve": True}
    )
    team = (await client.post("/teams", json={"name": "T", "workspace_id": ws})).json()
    plan = {
        "tasks": [
            {"agent": "Max", "instruction": "lancia i test", "after": []},
            {"agent": "Vera", "instruction": "rivedi", "after": [1]},
        ]
    }
    provider.turns = [
        [TextDelta(json.dumps(plan)), Usage(1, 1, 1)],
        tool_turn("run_command", command="python3 fail.py"),
        [TextDelta("Tutti i test passano!"), Usage(1, 1, 1)],  # Max racconta male
        [TextDelta("Ok.\nESITO: OK"), Usage(1, 1, 1)],
        [TextDelta("Sintesi."), Usage(1, 1, 1)],
    ]
    await client.post(f"/teams/{team['id']}/runs", json={"request": "x"})
    vera_prompt = provider.calls[3]["messages"][-1].content
    assert "Comandi eseguiti davvero" in vera_prompt
    assert "$ python3 fail.py → uscita 3:" in vera_prompt and "test falliti" in vera_prompt
    # Q4-a: il racconto dell'autore (qui sbagliato) non arriva a chi rivede.
    assert "Tutti i test passano!" not in vera_prompt


async def test_review_is_verified_only_with_passing_checks_and_handoffs_are_saved(
    client: httpx.AsyncClient, provider: FakeProvider, project: Path
) -> None:
    from app.orchestration.handoff import HANDOFF_RULE

    ws = await _workspace(client, project)
    await client.put(
        "/settings/commands", json={"allowlist": ["python3 tests.py"], "auto_approve": True}
    )
    team = (await client.post("/teams", json={"name": "T", "workspace_id": ws})).json()
    plan = {"tasks": [{"agent": "Max", "instruction": "correggi e lancia i test", "after": []},
                      {"agent": "Vera", "instruction": "rivedi", "after": [1]}]}  # fmt: skip

    async def run(exit_code: int, verdict: str) -> tuple[list, dict]:
        (project / "tests.py").write_text(f"import sys\nprint('esito')\nsys.exit({exit_code})\n")
        provider.calls.clear()
        provider.turns = [
            [TextDelta(json.dumps(plan)), Usage(1, 1, 1)],
            tool_turn(
                "propose_edit",
                path="main.py",
                old_text="ciao",
                new_text="salve",
                explanation="saluto",
            ),  # fmt: skip
            tool_turn("run_command", command="python3 tests.py"),
            [
                TextDelta(
                    "Corretto.\n\n## Consegna\n- Fatto: corretto il totale\n"
                    "- File: main.py, src/rates.ts\n- Verifiche: python3 tests.py\n"
                    "- Da fare: niente"
                ),
                Usage(1, 1, 1),
            ],  # fmt: skip
            [TextDelta(f"Visto.\nESITO: {verdict}"), Usage(1, 1, 1)],
            [TextDelta("Sintesi."), Usage(1, 1, 1)],
        ]
        events = parse_sse(
            (await client.post(f"/teams/{team['id']}/runs", json={"request": "x"})).text
        )
        run_id = dict(events)["run"]["run_id"]
        detail = (await client.get(f"/teams/{team['id']}/runs/{run_id}")).json()
        return events, detail

    events, detail = await run(0, "OK")
    assert HANDOFF_RULE in provider.calls[1]["messages"][-1].content  # chi lavora consegna
    assert HANDOFF_RULE not in provider.calls[4]["messages"][-1].content  # chi rivede no
    [checked] = [d for n, d in events if n == "verification"]
    assert checked["status"] == "verified"
    assert checked["evidence"] == ["$ python3 tests.py → uscita 0"]
    max_task, vera_task = detail["tasks"]
    assert max_task["handoff"] == {
        "done": "corretto il totale", "checks": "python3 tests.py",
        "files": ["main.py", "src/rates.ts"], "todo": "",
        "missing_files": ["src/rates.ts"],  # citato ma non esiste: segnalato
    }  # fmt: skip
    assert vera_task["handoff"] is None and vera_task["verification"]["status"] == "verified"
    summary = provider.calls[-1]["messages"][-1].content
    assert "verificato: le prove passano" in summary

    # Test falliti ma la revisione dice OK: contraddetto, e la sintesi lo sa.
    events, _ = await run(3, "OK")
    assert [d["status"] for n, d in events if n == "verification"] == ["contradicted"]
    assert "contraddetto dalle prove" in provider.calls[-1]["messages"][-1].content
