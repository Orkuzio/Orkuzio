"""Modifiche applicate da sole: solo se provate, tutte o nessuna, annullabili insieme."""

from pathlib import Path

import httpx
import pytest

from app.config import Settings
from app.llm.base import TextDelta, Usage
from app.sandbox import runner
from app.sandbox.runner import SandboxResult
from app.security import policy
from app.services import proposals
from app.services.chat.auto_apply import TEST_FILE
from app.services.chat.judge import NAMED_FILE
from app.tools import commands
from tests.conftest import FakeProvider, parse_sse, tool_turn

OLD_TEST = "def test_due():\n    assert True\n"


@pytest.fixture
def project(tmp_path: Path, settings: Settings) -> Path:
    root = tmp_path / "conti"
    (root / "tests").mkdir(parents=True)
    (root / "requirements.txt").write_text("pytest\n")
    (root / "uno.py").write_text("UNO = 1\n")
    (root / "tests" / "test_due.py").write_text(OLD_TEST)
    settings.workspace_roots = [str(tmp_path)]
    return root


@pytest.fixture
def outcome(monkeypatch: pytest.MonkeyPatch) -> dict[str, int]:
    result = {"code": 0}

    async def run(_ws, _root, _argv, overlay=None, limit_s=0):  # noqa: ANN001, ANN202
        return SandboxResult(result["code"] if overlay is not None else 0, "", 5)

    monkeypatch.setattr(commands, "sandbox_ready", lambda: True)
    monkeypatch.setattr(runner, "run", run)
    return result


def create(path: str = "due.py") -> list:
    return tool_turn("create_file", path=path, content="DUE = 2\n", explanation="x")


def edit(path: str, old: str, new: str) -> list:
    return tool_turn("propose_edit", path=path, old_text=old, new_text=new, explanation="x")


DONE = [TextDelta("Fatto."), Usage(10, 5, 100)]


async def chat(
    client: httpx.AsyncClient, root: Path, on: bool = True, request: str = "Fallo"
) -> list[tuple[str, dict]]:
    ws = (await client.post("/workspaces", json={"name": "C", "root_path": str(root)})).json()
    assert ws["auto_apply"] is False  # spenta di serie
    if on:
        changed = await client.patch(f"/workspaces/{ws['id']}", json={"auto_apply": True})
        assert changed.json()["auto_apply"] is True
    response = await client.post("/chat", json={"workspace_id": ws["id"], "content": request})
    return parse_sse(response.text)


def notices(events: list[tuple[str, dict]]) -> str:
    return " ".join(d["text"] for n, d in events if n == "notice")


async def test_verified_edits_are_applied_and_undone_together(
    client: httpx.AsyncClient, provider: FakeProvider, project: Path, outcome: dict
) -> None:
    provider.turns = [create(), edit("uno.py", "UNO = 1", "UNO = 11"),
                      edit("uno.py", "UNO = 11", "UNO = 111"), DONE]  # fmt: skip
    events = await chat(client, project)
    assert (project / "due.py").read_text() == "DUE = 2\n"
    assert (project / "uno.py").read_text() == "UNO = 111\n"
    ids = dict(events)["done"]["auto_applied"]
    assert len(ids) == 3
    # Dopo un ricaricamento la chat sa ancora che cosa annullare.
    conversation = dict(events)["meta"]["conversation_id"]
    saved = (await client.get(f"/conversations/{conversation}")).json()["messages"]
    assert saved[-1]["meta"]["auto_applied"] == ids

    undone = await client.post("/proposals/revert", json={"proposal_ids": ids})
    assert undone.status_code == 200
    assert not (project / "due.py").exists()
    assert (project / "uno.py").read_text() == "UNO = 1\n"


async def test_off_by_default_nothing_is_applied(
    client: httpx.AsyncClient, provider: FakeProvider, project: Path, outcome: dict
) -> None:
    provider.turns = [create(), DONE]
    events = await chat(client, project, on=False)
    assert not (project / "due.py").exists() and "auto_applied" not in dict(events)["done"]
    assert "a mano" not in notices(events)


async def test_failing_tests_leave_the_edits_to_the_user(
    client: httpx.AsyncClient, provider: FakeProvider, project: Path, outcome: dict
) -> None:
    outcome["code"] = 1
    provider.turns = [create(), DONE, DONE, DONE]
    events = await chat(client, project)
    assert not (project / "due.py").exists() and "non le hanno confermate" in notices(events)


@pytest.mark.parametrize(
    ("turn", "why"),
    [
        (edit("tests/test_due.py", "    assert True", "    pass"), "un test che c'era già"),
        (create(".github/run.py"), "nascosto"),
    ],
)
async def test_doubtful_edits_wait_for_the_user(
    client: httpx.AsyncClient, provider: FakeProvider, project: Path, outcome: dict,
    turn: list, why: str,
) -> None:  # fmt: skip
    provider.turns = [create(), turn, DONE]
    events = await chat(client, project)
    assert why in notices(events)
    assert not (project / "due.py").exists()  # nemmeno quella sicura: tutte o nessuna
    assert (project / "tests" / "test_due.py").read_text() == OLD_TEST


async def test_external_content_leaves_the_edits_to_the_user(
    client: httpx.AsyncClient, provider: FakeProvider, project: Path, outcome: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    # I test sono già passati quando arriva la pagina: conta anche dopo.
    provider.turns = [create(), tool_turn("run_command", command="pytest", reason="x"), DONE]
    monkeypatch.setattr(policy, "tainted", lambda _id: True)
    monkeypatch.setattr(policy, "decide", lambda *_: policy.Decision(True))
    events = await chat(client, project)
    assert "contenuto esterno" in notices(events) and not (project / "due.py").exists()


async def test_a_write_that_fails_halfway_puts_everything_back(
    client: httpx.AsyncClient, provider: FakeProvider, project: Path, outcome: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    write = proposals._atomic_write  # noqa: SLF001

    def broken(target: Path, content: str) -> None:
        if target.name == "due.py":
            raise OSError("disco pieno")
        write(target, content)

    monkeypatch.setattr(proposals, "_atomic_write", broken)
    provider.turns = [edit("uno.py", "UNO = 1", "UNO = 11"), create(), DONE]
    events = await chat(client, project)
    assert "non sono riuscito" in notices(events)
    assert (project / "uno.py").read_text() == "UNO = 1\n"
    conversation = dict(events)["meta"]["conversation_id"]
    rows = (await client.get(f"/proposals?conversation_id={conversation}")).json()
    assert {r["status"] for r in rows} == {"pending"}


def test_test_files_are_recognised() -> None:
    for path in ("tests/a.py", "src/test_a.py", "a.spec.ts", "x/a_test.go", "src/__tests__/a.js"):
        assert TEST_FILE.search(path), path
    for path in ("src/latest.py", "contest.py", "attestati/a.py"):
        assert not TEST_FILE.search(path), path


async def test_a_file_named_in_the_request_must_exist(
    client: httpx.AsyncClient, provider: FakeProvider, project: Path, outcome: dict
) -> None:
    provider.turns = [create("parti/calculo.py"), DONE]
    events = await chat(client, project, request="Sposta i conti in parti/calcolo.py.")
    assert "ha un dubbio" in notices(events)
    asked = provider.calls[-1]["messages"][-1].content
    assert "parti/calcolo.py" in asked and "questo file non c'è" in asked
    assert not (project / "parti").exists()


async def test_the_named_files_that_exist_or_are_created_are_fine(
    client: httpx.AsyncClient, provider: FakeProvider, project: Path, outcome: dict
) -> None:
    provider.turns = [create("parti/calcolo.py"), DONE]
    events = await chat(client, project, request="Da ./tests/test_due.py a parti/calcolo.py")
    assert (project / "parti" / "calcolo.py").exists() and "a mano" not in notices(events)


def test_files_named_in_a_request() -> None:
    text = "Sposta a/b.py (e ./c/d.test.ts, vedi https://sito.it/x/y.html) il 3/4 o e/f; g/h.py."
    assert NAMED_FILE.findall(text) == ["a/b.py", "c/d.test.ts", "g/h.py"]
