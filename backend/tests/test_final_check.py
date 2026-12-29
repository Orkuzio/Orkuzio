"""La chat prova il lavoro prima di consegnarlo."""

from pathlib import Path

import httpx
import pytest

from app.config import Settings
from app.llm.base import ChatEvent, TextDelta, Usage
from app.sandbox import runner
from app.sandbox.runner import SandboxResult
from app.services.chat.final_check import (
    _blame,
    _concerns,
    _covers_everything,
    python_problems,
)
from app.tools import commands
from tests.conftest import FakeProvider, parse_sse, tool_turn

GOOD = "def due():\n    return 2\n"
FAILED = "FAILED tests/test_due.py::test_due - assert 3 == 2\n1 failed\n"


@pytest.fixture
def project(tmp_path: Path, settings: Settings) -> Path:
    root = tmp_path / "conti"
    (root / "tests").mkdir(parents=True)
    (root / "requirements.txt").write_text("pytest\n")
    (root / "tests" / "test_due.py").write_text("def test_due():\n    pass\n")
    settings.workspace_roots = [str(tmp_path)]
    return root


class Sandbox:
    """Finta: esiti in ordine per le prove con le modifiche; `before` per quelle senza."""

    def __init__(self, *results: tuple[int, str], before: tuple[int, str] = (0, "")) -> None:
        self.results, self.before = list(results), before
        self.calls: list[tuple[list[str], bool]] = []

    async def __call__(self, _ws, _root, argv, overlay=None, limit_s=0):  # noqa: ANN001, ANN204
        self.calls.append((argv, overlay is not None))
        code, output = self.results.pop(0) if overlay is not None else self.before
        return SandboxResult(code, output, 5)


def use(monkeypatch: pytest.MonkeyPatch, sandbox: Sandbox) -> Sandbox:
    monkeypatch.setattr(commands, "sandbox_ready", lambda: True)
    monkeypatch.setattr(runner, "run", sandbox)
    return sandbox


def answer(text: str) -> list:
    return [TextDelta(text), Usage(10, 5, 100)]


def create(content: str, path: str = "due.py") -> list:
    return tool_turn("create_file", path=path, content=content, explanation="x")


async def chat(
    client: httpx.AsyncClient, root: Path, content: str = "Aggiungi due() in due.py"
) -> tuple[list[tuple[str, dict]], list[dict]]:
    ws = await client.post("/workspaces", json={"name": "Conti", "root_path": str(root)})
    response = await client.post(
        "/chat", json={"workspace_id": ws.json()["id"], "content": content}
    )
    events = parse_sse(response.text)
    conversation = dict(events)["meta"]["conversation_id"]
    saved = (await client.get(f"/conversations/{conversation}")).json()["messages"]
    return events, saved


async def test_failing_tests_go_back_to_the_model_before_the_answer(
    client: httpx.AsyncClient, provider: FakeProvider, project: Path, monkeypatch
) -> None:  # noqa: ANN001
    sandbox = use(monkeypatch, Sandbox((1, FAILED), (0, "1 passed")))
    provider.turns = [
        create("def due():\n    return 3\n"), answer("Fatto, tutti i test passano."),
        create(GOOD), answer("Corretto."),
    ]  # fmt: skip
    events, saved = await chat(client, project)

    assert [c[0] for c in sandbox.calls] == [["python", "-m", "pytest", "-q"]] * 3
    names = [name for name, _ in events]
    assert names[-1] == "done" and names.count("retract") == 2
    # Il modello riceve il test che fallisce; la prima risposta non resta nella chat.
    nudge = provider.calls[2]["messages"][-1]
    assert nudge.role == "user" and "test_due" in nudge.content
    texts = [m["content"] for m in saved if m["role"] == "assistant" and m["content"]]
    assert texts == ["Corretto."]
    # L'esito è un comando vero, salvato come gli altri e prima della risposta.
    assert [m["role"] for m in saved][-3:] == ["assistant", "tool", "assistant"]
    assert "1 passed" in saved[-2]["content"]


async def test_after_two_fixes_the_answer_says_it_still_fails(
    client: httpx.AsyncClient, provider: FakeProvider, project: Path, monkeypatch
) -> None:  # noqa: ANN001
    use(monkeypatch, Sandbox(*[(1, FAILED)] * 3))
    provider.turns = [create(GOOD), *[answer("Tutti i test passano.")] * 3]
    events, saved = await chat(client, project)
    assert events[-1][0] == "done" and len(provider.calls) == 4
    assert "la verifica automatica fallisce ancora" in saved[-1]["content"]


async def test_failures_from_before_are_not_blamed_on_this_work(
    client: httpx.AsyncClient, provider: FakeProvider, project: Path, monkeypatch
) -> None:  # noqa: ANN001
    use(monkeypatch, Sandbox((1, FAILED), before=(1, FAILED)))
    provider.turns = [create(GOOD), answer("Fatto.")]
    events, saved = await chat(client, project)
    assert any("falliva già prima" in d.get("text", "") for n, d in events if n == "notice")
    assert saved[-1]["content"] == "Fatto."


async def test_tests_run_by_the_model_after_the_last_edit_are_not_repeated(
    client: httpx.AsyncClient, provider: FakeProvider, project: Path, monkeypatch
) -> None:  # noqa: ANN001
    sandbox = use(monkeypatch, Sandbox((0, "1 passed")))
    provider.turns = [
        create(GOOD), tool_turn("run_command", command="pytest", reason="x"), answer("Fatto.")
    ]  # fmt: skip
    events, _ = await chat(client, project)
    assert len(sandbox.calls) == 1 and events[-1][0] == "done"


async def test_nothing_runs_without_the_sandbox_or_without_code_changes(
    client: httpx.AsyncClient, provider: FakeProvider, project: Path, monkeypatch
) -> None:  # noqa: ANN001
    sandbox = use(monkeypatch, Sandbox())
    provider.turns = [create("# Note\n", "NOTE.md"), answer("Fatto.")]
    await chat(client, project)
    assert sandbox.calls == []


async def test_undefined_names_are_caught_even_without_a_sandbox(
    client: httpx.AsyncClient, provider: FakeProvider, project: Path
) -> None:
    provider.turns = [
        create("def due():\n    valore = 2\n    return valroe\n"), answer("Fatto."),
        create(GOOD), answer("Corretto."),
    ]  # fmt: skip
    events, saved = await chat(client, project)
    assert "due.py:3: il nome `valroe` non è definito" in provider.calls[2]["messages"][-1].content
    assert "retract" in [n for n, _ in events] and saved[-1]["content"] == "Corretto."


def test_undefined_names_only_when_certain() -> None:
    def names(source: str, original: str | None = None) -> list[str]:
        return python_problems("a.py", source, original)

    assert names("def f(x):\n    return y\n") == ["a.py:2: il nome `y` non è definito"]
    for fine in (
        "import os\nfrom a import b as c\nprint(os, c, __file__)\n",
        "def f():\n    global K\n    K = 1\n\ndef g():\n    return K\n",
        "class A:\n    x: int = 1\n    y = x\n    def m(self):\n        return __class__\n",
        "from m import *\nprint(qualunque)\n",
        "try:\n    unicode\nexcept NameError:\n    unicode = str\n",
        "def f(xs):\n    return [n for x in xs if (n := x)]\n",
        "try:\n    pass\nexcept OSError as e:\n    print(e)\n",
    ):
        assert names(fine) == [], fine
    # Già così prima, o già illeggibile: non è colpa di questo lavoro.
    assert names("print(y)\nz = 1\n", "print(y)\n") == []
    assert names("print y\n", "print y\n") == []
    assert "errore di sintassi" in names("def f(:\n")[0]


def test_which_commands_prove_everything_and_whose_fault_it_is() -> None:
    assert all(map(_covers_everything, ("pytest", "python -m pytest tests/ -q", "npm test")))
    partial = (
        "pytest tests/test_a.py",
        "pytest -k uno",
        "pytest --lf",
        "ls",
        "python -m pytest -m x",
    )
    assert not any(map(_covers_everything, partial))
    other = FAILED.replace("test_due -", "test_altro -")
    assert _blame(FAILED, 0, "") and _blame(FAILED, 5, "") and _blame(FAILED, 1, other)
    assert not _blame(FAILED, 1, FAILED) and not _blame("No module named pytest", 1, "")


async def test_already_failing_tests_are_not_excused_when_the_request_is_about_them(
    client: httpx.AsyncClient, provider: FakeProvider, project: Path, monkeypatch
) -> None:  # noqa: ANN001
    """Visto dal vivo: «due test non passano, sistemali», uno corretto e l'altro scusato."""
    request = "Due test non passano: sistema quello che è sbagliato."
    use(monkeypatch, Sandbox((1, FAILED), (0, "2 passed"), before=(1, FAILED)))
    provider.turns = [create(GOOD), answer("Fatto."), create(GOOD + "\n"), answer("Corretti.")]
    _, saved = await chat(client, project, request)
    asked = provider.calls[2]["messages"][-1].content
    assert "fallivano già prima" in asked and "assert 3 == 2" in asked
    assert saved[-1]["content"] == "Corretti."


async def test_already_failing_tests_are_asked_once_and_then_told_to_the_user(
    client: httpx.AsyncClient, provider: FakeProvider, project: Path, monkeypatch
) -> None:  # noqa: ANN001
    use(monkeypatch, Sandbox((1, FAILED), (1, FAILED), before=(1, FAILED)))
    provider.turns = [create(GOOD), answer("Fatto."), answer("Non c'entrano.")]
    _, saved = await chat(client, project, "Sistema i test rossi")
    assert saved[-1]["content"].startswith("Non c'entrano.")
    assert "`tests/test_due.py::test_due`" in saved[-1]["content"]


async def test_unrelated_failing_tests_stay_out_of_the_work(
    client: httpx.AsyncClient, provider: FakeProvider, project: Path, monkeypatch
) -> None:  # noqa: ANN001
    use(monkeypatch, Sandbox((1, FAILED), before=(1, FAILED)))
    provider.turns = [create(GOOD), answer("Fatto.")]
    _, saved = await chat(client, project)
    assert saved[-1]["content"] == "Fatto." and len(provider.calls) == 2


def test_fixing_one_of_the_failing_tests_means_the_others_matter_too() -> None:
    two = FAILED + "FAILED tests/test_due.py::test_tre - x\n"
    assert _concerns("Sistema gli orari", FAILED, two)
    assert not _concerns("Sistema gli orari", FAILED, FAILED)
    assert not _concerns("Attesta la contestazione", FAILED, FAILED)


async def test_a_red_test_that_now_passes_is_checked_against_the_written_rules(
    client: httpx.AsyncClient, provider: FakeProvider, project: Path, monkeypatch
) -> None:  # noqa: ANN001
    """Visto dal vivo: il codice giusto cambiato per far passare un test contrario al README."""
    (project / "README.md").write_text("Regola: due() restituisce 2.\n")
    use(monkeypatch, Sandbox((1, FAILED), (0, "1 passed"), (0, "1 passed"), before=(1, FAILED)))
    provider.turns = [
        tool_turn("run_command", command="pytest", reason="x"),
        create("def due():\n    return 3\n"), answer("Ora passa."),
        create(GOOD), answer("Il test era sbagliato."),
    ]  # fmt: skip
    events, saved = await chat(client, project, "Un test non passa: vale il README.")
    asked = provider.calls[3]["messages"][-1].content
    assert "tests/test_due.py::test_due" in asked and "due() restituisce 2" in asked
    assert "+    return 3" in asked and "vale il README" in asked
    assert len(provider.calls) == 5  # chiesto una volta sola
    assert events[-1][0] == "done" and saved[-1]["content"] == "Il test era sbagliato."
    texts = [m["content"] for m in saved if m["role"] == "assistant" and m["content"]]
    assert "Ora passa." not in texts


class Clock:
    """Il tempo del giro: scatta quando il modello viene chiamato."""

    def __init__(self, provider: FakeProvider, minutes: list[float]) -> None:
        self.provider, self.minutes = provider, minutes

    def monotonic(self) -> float:
        n = len(self.provider.calls)
        return 60 * self.minutes[min(n, len(self.minutes) - 1)]


def clock(monkeypatch: pytest.MonkeyPatch, provider: FakeProvider, *minutes: float) -> None:
    from app.services.chat import stream

    monkeypatch.setattr(stream, "time", Clock(provider, list(minutes)))


async def test_when_time_is_running_out_the_chat_is_asked_to_close(
    client: httpx.AsyncClient, provider: FakeProvider, project: Path, monkeypatch
) -> None:  # noqa: ANN001
    use(monkeypatch, Sandbox((0, "1 passed")))
    clock(monkeypatch, provider, 0, 17)
    provider.turns = [create(GOOD), answer("Fatto.")]
    events, saved = await chat(client, project)
    assert any("Tempo quasi finito" in d.get("text", "") for n, d in events if n == "notice")
    assert "il tempo a disposizione" in provider.calls[1]["messages"][-1].content
    offered = {t["function"]["name"] for t in provider.calls[1]["tools"]}
    assert "propose_edit" in offered and not offered & {"read_file", "run_command"}
    assert events[-1][0] == "done" and saved[-1]["content"] == "Fatto."


async def test_out_of_time_with_proposals_ends_with_an_answer_not_an_error(
    client: httpx.AsyncClient, provider: FakeProvider, project: Path, monkeypatch
) -> None:  # noqa: ANN001
    """Visto dal vivo: codice pronto e giusto, e in chat solo «Budget esaurito»."""
    use(monkeypatch, Sandbox((0, "1 passed")))
    clock(monkeypatch, provider, 0, 21)
    provider.turns = [create(GOOD)]
    events, saved = await chat(client, project)
    names = [n for n, _ in events]
    assert names[-1] == "done" and "error" not in names and len(provider.calls) == 1
    last = saved[-1]["content"]
    assert "Mi sono fermato prima di finire" in last and "tempo 21 min/20 min" in last
    assert "`due.py`" in last and "I test del progetto passano" in last
    assert dict(events)["token"]["text"] == last


async def test_out_of_time_the_answer_admits_failing_tests(
    client: httpx.AsyncClient, provider: FakeProvider, project: Path, monkeypatch
) -> None:  # noqa: ANN001
    use(monkeypatch, Sandbox((1, FAILED)))
    clock(monkeypatch, provider, 0, 21)
    provider.turns = [create(GOOD)]
    _, saved = await chat(client, project)
    assert "la verifica automatica fallisce ancora" in saved[-1]["content"]
    assert "passano" not in saved[-1]["content"]


async def test_out_of_time_while_writing_drops_the_half_sentence(
    client: httpx.AsyncClient, provider: FakeProvider, project: Path, monkeypatch
) -> None:  # noqa: ANN001
    use(monkeypatch, Sandbox((0, "1 passed")))
    clock(monkeypatch, provider, 0, 1, 21)
    long = " ".join(f"parola{n}" for n in range(3000))
    provider.turns = [create(GOOD), answer(long)]
    events, saved = await chat(client, project)
    assert events[-1][0] == "done" and "retract" in [n for n, _ in events]
    assert not any("parola1 " in m["content"] for m in saved)
    assert "Mi sono fermato" in saved[-1]["content"]


async def test_out_of_time_without_proposals_is_still_an_error(
    client: httpx.AsyncClient, provider: FakeProvider, project: Path, monkeypatch
) -> None:  # noqa: ANN001
    use(monkeypatch, Sandbox())
    clock(monkeypatch, provider, 0, 1, 21)
    provider.turns = [create(GOOD), tool_turn("withdraw_edit", path="due.py")]
    events, _ = await chat(client, project)
    assert events[-1][0] == "error" and "Budget esaurito" in events[-1][1]["message"]


async def test_who_already_corrected_the_test_is_not_asked_again(
    client: httpx.AsyncClient, provider: FakeProvider, project: Path, monkeypatch
) -> None:  # noqa: ANN001
    """Visto dal vivo: test corretto secondo il README, poi disfatto per la domanda."""
    use(monkeypatch, Sandbox((1, FAILED), (0, "1 passed"), before=(1, FAILED)))
    provider.turns = [
        tool_turn("run_command", command="pytest", reason="x"),
        tool_turn("propose_edit", path="tests/test_due.py", old_text="    pass", explanation="x",
                  new_text="    assert True"),
        answer("Il test era sbagliato."),
    ]  # fmt: skip
    _, saved = await chat(client, project, "Un test non passa")
    assert len(provider.calls) == 3 and saved[-1]["content"] == "Il test era sbagliato."


async def test_an_announcement_is_not_the_final_answer(
    client: httpx.AsyncClient, provider: FakeProvider, project: Path, monkeypatch
) -> None:  # noqa: ANN001
    """Visto dal vivo: «Rileggo per l'ultima volta i file» consegnato come risposta."""
    use(monkeypatch, Sandbox((0, "1 passed")))
    clock(monkeypatch, provider, 0, 17)
    reading = tool_turn("read_file", path="due.py")
    provider.turns = [create(GOOD), [TextDelta("Rileggo i file."), *reading], answer("Fatto.")]
    _, saved = await chat(client, project)
    assert saved[-1]["content"] == "Fatto."


async def test_stuck_with_proposals_and_no_better_model_ends_with_an_answer(
    client: httpx.AsyncClient, provider: FakeProvider, project: Path, monkeypatch
) -> None:  # noqa: ANN001
    use(monkeypatch, Sandbox((0, "1 passed")))
    empty: list[ChatEvent] = [Usage(10, 5, 100)]
    provider.turns = [create(GOOD), *[empty] * 8]  # poi solo risposte vuote
    ws = await client.post("/workspaces", json={"name": "Conti", "root_path": str(project)})
    response = await client.post("/chat", json={
        "workspace_id": ws.json()["id"], "content": "Aggiungi due()", "model": "auto",
    })  # fmt: skip
    events = parse_sse(response.text)
    assert events[-1][0] == "done", events[-1]
    text = [d["text"] for n, d in events if n == "token"][-1]
    assert "Mi sono fermato prima di finire" in text and "`due.py`" in text
