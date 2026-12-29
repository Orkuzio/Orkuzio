"""Il giudice sull'obiettivo: una regola alla volta, con una seconda lettura che conferma."""

import time
from pathlib import Path

import httpx
import pytest

from app.config import Settings
from app.llm.base import ChatMessage, ProviderError, TextDelta, Usage
from app.sandbox import runner
from app.sandbox.runner import SandboxResult
from app.services.chat import judge as goal
from app.services.chat.judge import Evidence, judge, outcome, rules, sentences
from app.tools import commands
from tests.conftest import FakeProvider, parse_sse, tool_turn

REQUEST = "Aggiungi la funzione due() in due.py: deve restituire il numero 2."
NO = "ESITO: VIOLATA - due() restituisce 3, voluto 2"
GOOD, BAD = "def due():\n    return 2\n", "def due():\n    return 3\n"


def wrong_when_three(question: str) -> str:
    """Un giudice che sa leggere: protesta solo se nel codice c'è il 3."""
    wrong = "return 3" in question and "FRASE DELLA RICHIESTA" in question
    return NO if wrong else "ESITO: RISPETTATA"


@pytest.fixture
def project(tmp_path: Path, settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "conti"
    (root / "tests").mkdir(parents=True)
    (root / "requirements.txt").write_text("pytest\n")
    (root / "tests" / "test_uno.py").write_text("def test_uno():\n    assert True\n")
    settings.workspace_roots = [str(tmp_path)]

    async def run(_ws, _root, _argv, overlay=None, limit_s=0):  # noqa: ANN001, ANN202
        return SandboxResult(0, "1 passed", 5)

    monkeypatch.setattr(commands, "sandbox_ready", lambda: True)
    monkeypatch.setattr(runner, "run", run)
    return root


def create(content: str) -> list:
    return tool_turn("create_file", path="due.py", content=content, explanation="x")


def answer(text: str) -> list:
    return [TextDelta(text), Usage(10, 5, 100)]


async def chat(
    client: httpx.AsyncClient, root: Path, auto_apply: bool = False, request: str = REQUEST
) -> tuple[list[tuple[str, dict]], str]:
    ws = (await client.post("/workspaces", json={"name": root.name, "root_path": str(root)})).json()
    if auto_apply:
        await client.patch(f"/workspaces/{ws['id']}", json={"auto_apply": True})
    response = await client.post("/chat", json={"workspace_id": ws["id"], "content": request})
    events = parse_sse(response.text)
    conversation = dict(events)["meta"]["conversation_id"]
    saved = (await client.get(f"/conversations/{conversation}")).json()["messages"]
    return events, saved[-1]["content"]


def notices(events: list[tuple[str, dict]]) -> str:
    return " ".join(d["text"] for n, d in events if n == "notice")


async def test_a_confirmed_defect_goes_back_to_the_model(
    client: httpx.AsyncClient, provider: FakeProvider, project: Path
) -> None:
    provider.judge = wrong_when_three
    provider.turns = [create(BAD), answer("Fatto."), create(GOOD), answer("Corretto.")]
    events, text = await chat(client, project)
    asked = provider.calls[2]["messages"][-1]
    assert asked.role == "user" and "due() restituisce 3" in asked.content
    assert text == "Corretto." and events[-1][0] == "done"
    detail = next(d["detail"] for n, d in events if n == "notice" and d.get("detail"))
    assert "due() restituisce 3" in detail
    # Il giudice non vede la conversazione: solo richiesta, regole e codice.
    assert all("Fatto." not in q for q in provider.judged)


async def test_an_unconfirmed_doubt_is_dropped(
    client: httpx.AsyncClient, provider: FakeProvider, project: Path
) -> None:
    provider.judge = lambda q: "ESITO: RISPETTATA" if "Un altro revisore" in q else NO
    provider.turns = [create(GOOD), answer("Fatto.")]
    events, text = await chat(client, project)
    assert text == "Fatto." and len(provider.calls) == 2
    assert "segnala qualcosa" not in notices(events)


async def test_when_the_model_disagrees_the_user_is_told(
    client: httpx.AsyncClient, provider: FakeProvider, project: Path
) -> None:
    provider.judge = wrong_when_three
    provider.turns = [create(BAD), answer("Fatto."), answer("È giusto così.")]
    events, text = await chat(client, project, auto_apply=True)
    # Niente di nuovo da guardare: non si ricomincia, ma il dubbio resta scritto.
    assert text.startswith("È giusto così.") and "Da controllare" in text
    assert len(provider.calls) == 3
    assert not (project / "due.py").exists() and "ha un dubbio" in notices(events)


async def test_the_work_goes_back_at_most_twice(
    client: httpx.AsyncClient, provider: FakeProvider, project: Path
) -> None:
    provider.judge = lambda q: NO if "RICHIESTA DA" in q else "ESITO: NON RIGUARDA"
    turns = [[create(f"{BAD}# {i}\n"), answer(f"Giro {i}.")] for i in range(5)]
    provider.turns = [t for pair in turns for t in pair]
    _, text = await chat(client, project)
    assert text.startswith("Giro 2.") and "Da controllare" in text


async def test_automatic_edits_need_its_yes_even_with_the_option_off(
    client: httpx.AsyncClient, provider: FakeProvider, project: Path
) -> None:
    current = (await client.get("/settings/auto")).json()
    assert current["judge_goal"] is True
    saved = await client.put("/settings/auto", json={**current, "judge_goal": False})
    assert saved.json()["judge_goal"] is False

    provider.turns = [create(GOOD), answer("Fatto.")]
    await chat(client, project)
    assert provider.judged == []  # spento, e le modifiche le guarda l'utente

    provider.turns = [create(GOOD), answer("Fatto.")]
    other = project.parent / "altri"
    project.rename(other)
    project = other
    await chat(client, project, auto_apply=True)
    assert provider.judged and (project / "due.py").read_text() == GOOD


async def test_a_judge_that_does_not_answer_is_not_a_yes(
    client: httpx.AsyncClient, provider: FakeProvider, project: Path
) -> None:
    provider.judge = lambda _q: "Non saprei."
    provider.turns = [create(GOOD), answer("Fatto.")]
    events, text = await chat(client, project, auto_apply=True)
    assert text == "Fatto." and not (project / "due.py").exists()
    assert "non è arrivato in fondo" in notices(events)


async def test_no_code_no_judge(
    client: httpx.AsyncClient, provider: FakeProvider, project: Path
) -> None:
    provider.turns = [answer("Il progetto ha un test solo.")]
    await chat(client, project, request="Quanti test ci sono in questo progetto?")
    assert provider.judged == []


async def test_a_short_yes_is_judged_with_the_request_before(
    client: httpx.AsyncClient, provider: FakeProvider, project: Path
) -> None:
    provider.turns = [answer("Lo farei così: due.py. Procedo?")]
    ws = (await client.post("/workspaces", json={"name": "C", "root_path": str(project)})).json()
    first = await client.post("/chat", json={"workspace_id": ws["id"], "content": REQUEST})
    conversation = dict(parse_sse(first.text))["meta"]["conversation_id"]
    provider.turns = [create(GOOD), answer("Fatto.")]
    await client.post("/chat", json={
        "workspace_id": ws["id"], "conversation_id": conversation, "content": "Sì, procedi",
    })  # fmt: skip
    assert len(provider.judged) == 1 and REQUEST in provider.judged[0].split("CONTROLLARE:")[1]


async def test_rules_that_never_concern_the_code_are_not_a_yes() -> None:
    async def ask(_messages: list[ChatMessage]) -> str:
        return "ESITO: NON RIGUARDA"

    assert not (await judge(EVIDENCE, ask)).ok


EVIDENCE = Evidence(REQUEST, "# Conti\n\n- Gli importi sono centesimi interi, mai decimali.\n"
                    "- `due.py`: il file dei numeri interi.\n", {"due.py": GOOD})  # fmt: skip


def test_rules_are_the_sentences_that_can_be_checked() -> None:
    text = (
        "# Titolo del progetto molto lungo\nUna regola che va\na capo e finisce. Sì.\n\n"
        "1. La seconda regola è questa qui.\n```\ncodice che non è una regola\n```\n"
    )
    assert sentences(text) == ["Una regola che va a capo e finisce.",
                               "La seconda regola è questa qui."]  # fmt: skip
    asked = rules(EVIDENCE)
    assert len(asked) == 2 and "centesimi" in asked[1]  # l'elenco dei file non è una regola
    long = "\n".join(f"- La regola numero {i} parla di altre cose." for i in range(60))
    many = rules(Evidence(REQUEST, long + "\n- La funzione restituisce sempre un numero.", {}))
    assert len(many) == 1 + goal.MAX_README_RULES and "restituisce sempre" in many[-1]


def test_missing_names_are_seen_without_asking(tmp_path: Path) -> None:
    request = "Aggiungi conti/calcolo.py con la funzione somma(a, b), che usa ErroreConti."
    good = "from conti.errori import ErroreConti\n\ndef somma(a, b):\n    raise ErroreConti\n"
    assert goal.facts(request, str(tmp_path), {"conti/calcolo.py": good}) == ()
    wrong = goal.facts(request, str(tmp_path), {"conti/calculo.py": "def somma(a, b): ..."})
    assert [p.rule for p in wrong] == ["conti/calcolo.py", "ErroreConti"]
    method = "class Conti:\n    def somma(self, a, b):\n        raise ErroreConti\n"
    buried = goal.facts(request, str(tmp_path), {"conti/calcolo.py": method})
    assert len(buried) == 1 and "metodo di Conti" in buried[0].rule


def test_files_imported_by_the_changed_ones(tmp_path: Path) -> None:
    for name in ("conti/errori.py", "conti/altro.py", "web/api.ts", "web/lib/uno.ts"):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(name)
    changed = {
        "conti/a.py": "import json\nfrom conti.errori import E\nfrom .altro import x\n",
        "web/lib/b.ts": "import { a } from '../api';\nimport x from \"./uno\";\n"
        "import r from 'react'",
    }
    assert goal.imported_files(str(tmp_path), changed) == {
        n: n for n in ("conti/errori.py", "conti/altro.py", "web/api.ts", "web/lib/uno.ts")
    }


def test_outcome_takes_the_last_line() -> None:
    assert outcome("ESITO: VIOLATA - no\nanzi\n**ESITO: RISPETTATA**")[0] == "RISPETTATA"
    assert outcome("ESITO: VIOLATA - 3 invece di 2.") == ("VIOLATA", "3 invece di 2")
    assert outcome("boh") == ("", "")


async def test_together_reads_everything_in_one_request() -> None:
    asked: list[str] = []

    async def ask(messages: list[ChatMessage]) -> str:
        asked.append(messages[-1].content)
        return NO if len(asked) == 2 else "1. ESITO: VIOLATA - 3\nconto\n**2. ESITO: RISPETTATA**"

    verdict = await judge(EVIDENCE, ask, together=True)
    assert len(asked) == 2 and [p.why for p in verdict.problems] == [NO[17:]]


async def test_out_of_time_or_broken_is_never_a_yes() -> None:
    async def fine(_messages: list[ChatMessage]) -> str:
        return "ESITO: RISPETTATA"

    async def broken(_messages: list[ChatMessage]) -> str:
        raise ProviderError("giù")

    assert (await judge(EVIDENCE, fine)).ok
    assert not (await judge(EVIDENCE, fine, deadline=time.monotonic() - 1)).ok
    assert not (await judge(EVIDENCE, broken)).ok
    huge = Evidence(REQUEST, "", {"due.py": GOOD, "tutto.py": "x" * (goal.FILES_CHARS + 1)})
    assert not (await judge(huge, fine)).ok  # non ha visto tutto il lavoro
