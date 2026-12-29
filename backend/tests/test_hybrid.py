"""Scrittura ibrida: il modello capace pianifica e rivede, quello locale scrive."""

import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from app.agents.auto import Rung
from app.llm.base import TextDelta, Usage
from app.llm.cli_agent import EFFORT, CliAgentProvider
from app.sandbox import runner as sandbox
from app.services.team import hybrid
from tests.conftest import FakeProvider, parse_sse
from tests.test_autocheck import fake_sandbox, php_project  # noqa: F401
from tests.test_team import plan, text_turn

TOOLS = frozenset({"tools"})


def code(text: str) -> list:
    return [TextDelta(f"```php\n{text}\n```"), Usage(20, 10, 100)]


def answer(data: dict) -> list:
    return [TextDelta(json.dumps(data)), Usage(100, 40, 100)]


def test_the_strongest_model_plans_and_a_local_one_writes() -> None:
    small = Rung("@o/small", False, False, TOOLS)
    writer = Rung("@o/writer", False, False, TOOLS)
    cloud = Rung("@c/claude", None, True, frozenset({"agent"}))
    roles = hybrid.choose_roles([small, writer, cloud], "@o/writer")
    assert roles is not None and roles.writer == writer
    assert roles.architects[0] == cloud
    # Senza cloud decide il locale più alto, che non è lo scrittore.
    local_only = hybrid.choose_roles([writer, small], "@o/writer")
    assert local_only is not None and local_only.architects == [small]
    assert hybrid.choose_roles([cloud]) is None  # nessuno scrittore locale
    assert hybrid.choose_roles([writer]) is None  # nessuno che pianifichi


def test_the_plan_is_read_and_applied_from_the_bottom_of_each_file() -> None:
    text = (
        'Ecco: {"contratto": "x", "modifiche": ['
        + ",".join(
            [
                '{"file": "a.php", "inizio": 3, "fine": 4, "istruzioni": "uno"}',
                '{"file": "a.php", "inizio": 10, "istruzioni": "due"}',
                '{"file": "a.php", "inizio": 4, "fine": 6, "istruzioni": "sovrapposta"}',
                '{"file": "./b.php", "nuovo": true, "istruzioni": "nuovo"}',
                '{"file": "c.php", "inizio": "x", "istruzioni": "righe sbagliate"}',
            ]
        )
        + "]}"
    )
    contract, edits = hybrid.parse_plan(text)
    assert contract == "x"
    assert [(e.file, e.start, e.end, e.new) for e in edits] == [
        ("a.php", 10, 10, False),
        ("a.php", 3, 4, False),
        ("b.php", 0, 0, True),
    ]
    with pytest.raises(ValueError):
        hybrid.parse_plan("non saprei")


async def _table(client: httpx.AsyncClient, root: Path) -> dict:
    ws = (await client.post("/workspaces", json={"name": "p", "root_path": str(root)})).json()
    return (await client.post("/teams", json={"name": "T", "workspace_id": ws["id"]})).json()


def switch_on(monkeypatch: pytest.MonkeyPatch) -> None:
    async def on(_: object) -> bool:
        return True

    monkeypatch.setattr(hybrid, "enabled", on)


async def test_the_table_writes_with_a_plan_and_a_local_writer(
    client: httpx.AsyncClient,
    provider: FakeProvider,
    php_project: Path,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    switch_on(monkeypatch)
    fake_sandbox(monkeypatch, 0, "No syntax errors detected")
    team = await _table(client, php_project)
    edit = {"file": "action.php", "inizio": 2, "fine": 2, "istruzioni": "somma"}
    provider.turns = [
        plan(("Max", "Correggi il totale"), ("Vera", "Rivedi")),
        answer({"cosa": ["total"], "simile": [], "file": []}),  # scrittore: cosa cercare
        answer({"contratto": "total somma", "modifiche": [edit]}),  # architetto: piano
        code("function total($a, $b) { return $a + $b; }"),  # scrittore
        answer({"correzioni": [
            {"file": "action.php", "cerca": "$a + $b", "sostituisci": "(int) $a + (int) $b"}
        ]}),  # architetto: rilettura
        text_turn("Va bene.\nESITO: OK"),
        text_turn("Riepilogo."),
    ]  # fmt: skip
    events = parse_sse(
        (await client.post(f"/teams/{team['id']}/runs", json={"request": "Sistema"})).text
    )
    inner = [d for n, d in events if n == "task_event"]
    proposals = [d["data"] for d in inner if d["event"] == "proposal"]
    assert len(proposals) == 2
    assert "(int) $a + (int) $b" in proposals[-1]["diff"]
    notices = [d["data"]["text"] for d in inner if d["event"] == "notice"]
    assert any(t.startswith("Scrittura ibrida") for t in notices)
    done = next(d for n, d in events if n == "task_done")
    assert done["status"] == "done"
    assert "1 scritte da" in done["output"] and "1 correzioni" in done["output"]
    # I token dello scrittore locale si contano a parte: sono quelli risparmiati.
    assert done["stats"]["local_tokens_out"] > 0 and done["stats"]["local_tokens_in"] > 0
    # Il file vero non cambia: sono proposte da approvare.
    assert "$a - $b" in (php_project / "action.php").read_text()
    # Chi rilegge vede anche che cosa era stato chiesto: con il solo diff non sa che cosa manca.
    reread = next(
        c["messages"][-1].content
        for c in provider.calls
        if c["messages"][0].content == hybrid.REVIEW_SYSTEM
    )
    assert "- action.php (righe 2-2): somma" in reread and "total somma" in reread
    assert "+function total($a, $b) { return $a + $b; }" in reread


async def test_what_the_writer_cannot_do_goes_to_the_architect(
    client: httpx.AsyncClient,
    provider: FakeProvider,
    php_project: Path,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    switch_on(monkeypatch)
    fake_sandbox(monkeypatch, 0, "No syntax errors detected")
    team = await _table(client, php_project)
    edit = {"file": "action.php", "inizio": 2, "fine": 2, "istruzioni": "somma"}
    provider.turns = [
        plan(("Max", "Correggi il totale"), ("Vera", "Rivedi")),
        answer({"cosa": ["total"]}),
        answer({"contratto": "", "modifiche": [edit]}),
        text_turn("Non so come fare."),  # scrittore, primo tentativo: niente codice
        text_turn("Ancora niente."),  # secondo
        code("function total($a, $b) { return $a + $b; }"),  # architetto, solo quel pezzo
        answer({"correzioni": []}),
        text_turn("Va bene.\nESITO: OK"),
        text_turn("Riepilogo."),
    ]  # fmt: skip
    events = parse_sse(
        (await client.post(f"/teams/{team['id']}/runs", json={"request": "Sistema"})).text
    )
    done = next(d for n, d in events if n == "task_done")
    assert "0 scritte da" in done["output"] and ", 1 da" in done["output"]


async def test_an_unreadable_plan_falls_back_to_the_usual_agent(
    client: httpx.AsyncClient,
    provider: FakeProvider,
    php_project: Path,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    switch_on(monkeypatch)
    fake_sandbox(monkeypatch, 0, "ok")
    team = await _table(client, php_project)
    provider.turns = [
        plan(("Max", "Spiega il totale"), ("Vera", "Rivedi")),
        answer({"cosa": ["total"]}),
        text_turn("Non saprei."),  # l'architetto non dà un piano
        text_turn("Il totale sottrae."),  # l'agente di sempre
        text_turn("Va bene.\nESITO: OK"),
        text_turn("Riepilogo."),
    ]  # fmt: skip
    events = parse_sse(
        (await client.post(f"/teams/{team['id']}/runs", json={"request": "Spiega"})).text
    )
    done = next(d for n, d in events if n == "task_done")
    assert done["status"] == "done" and done["output"] == "Il totale sottrae."


async def test_a_review_fix_that_breaks_the_syntax_is_discarded(
    client: httpx.AsyncClient,
    provider: FakeProvider,
    php_project: Path,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    switch_on(monkeypatch)

    async def run(workspace_id, root, argv, overlay=None, limit_s=0):  # noqa: ANN001, ANN202
        broken = "ROTTO" in (overlay or {}).get("action.php", "")
        return sandbox.SandboxResult(255 if broken else 0, "Parse error" if broken else "ok", 10)

    monkeypatch.setattr(sandbox, "docker_available", lambda: True)
    monkeypatch.setattr(sandbox, "run", run)
    team = await _table(client, php_project)
    edit = {"file": "action.php", "inizio": 2, "fine": 2, "istruzioni": "somma"}
    provider.turns = [
        plan(("Max", "Correggi il totale"), ("Vera", "Rivedi")),
        answer({"cosa": ["total"]}),
        answer({"contratto": "", "modifiche": [edit]}),
        code("function total($a, $b) { return $a + $b; }"),
        answer({"correzioni": [
            {"file": "action.php", "cerca": "$a + $b", "sostituisci": "ROTTO"}
        ]}),
        text_turn("Va bene.\nESITO: OK"),
        text_turn("Riepilogo."),
    ]  # fmt: skip
    events = parse_sse(
        (await client.post(f"/teams/{team['id']}/runs", json={"request": "Sistema"})).text
    )
    inner = [d for n, d in events if n == "task_event"]
    assert len([d for d in inner if d["event"] == "proposal"]) == 1
    assert any(
        "Correzione scartata" in d["data"].get("text", "") for d in inner if d["event"] == "notice"
    )


def test_the_review_is_skipped_only_when_everything_is_already_checked() -> None:
    reread = {"reread": True}
    skipped = hybrid.review_not_needed("Rendi dinamico l'ID", [reread], [True, True], True)
    assert skipped is not None and skipped.endswith("ESITO: OK")
    assert hybrid.review_not_needed("x", [reread], [True, False], True) is None  # prova fallita
    assert hybrid.review_not_needed("x", [reread], [], False) is None  # solo sintassi
    assert hybrid.review_not_needed("x", [reread, {}], [True], True) is None  # autore non riletto
    assert hybrid.review_not_needed("x", [None], [True], True) is None
    assert hybrid.review_not_needed("Fai anche la revisione", [reread], [True], True) is None


def test_a_change_to_tests_only_is_reviewed_unless_tests_were_asked() -> None:
    reread = {"reread": True}
    only_tests = ["tests/pricing.test.ts"]
    request = "Chi resta esattamente 7 giorni non ha lo sconto."
    assert hybrid.review_not_needed(request, [reread], [True], True, only_tests) is None
    for changed in (["src/pricing.ts", "tests/pricing.test.ts"], ["src/pricing.ts"]):
        assert hybrid.review_not_needed(request, [reread], [True], True, changed) is not None
    asked = "Aggiungi un test per il totale."
    assert hybrid.review_not_needed(asked, [reread], [True], True, only_tests) is not None
    for path in (
        "tests/x.php",
        "src/a.spec.ts",
        "lib/__tests__/a.js",
        "test_api.py",
        "CartTest.php",
    ):
        assert hybrid.TEST_PATH.search(path), path
    assert not hybrid.TEST_PATH.search("src/testimonials.ts")


def test_existing_tests_rewritten_without_being_asked_are_reviewed(tmp_path: Path) -> None:
    (tmp_path / "tests").mkdir()
    before = (
        'import { quote } from "../src/pricing.ts";\n\ntest("breve", () => {\n'
        "  assert.equal(quote(2), 10);\n});\n"
    )
    (tmp_path / "tests/pricing.test.ts").write_text(before)

    def found(content: str, path: str = "tests/pricing.test.ts") -> list[str]:
        return hybrid.rewritten_tests(str(tmp_path), {path: content, "src/pricing.ts": "x"})

    assert found(before.replace("10", "9")) == ["tests/pricing.test.ts"]
    assert found("") == ["tests/pricing.test.ts"]
    # Aggiungere un test, un import o cambiare le virgolette non riscrive niente.
    added = before.replace("{ quote }", "{ quote, total }") + 'test("sette", () => {});\n'
    assert found(added) == []
    assert found(before.replace('"', "'").replace("  assert", "    assert")) == []
    assert found("nuovo", "tests/altro.test.ts") == []
    assert found("x", "../fuori.test.ts") == []

    reread: dict[str, Any] = {"reread": True}
    changed = ["src/pricing.ts", "tests/pricing.test.ts"]
    request = "Chi resta esattamente 7 giorni non ha lo sconto."
    authors: list[dict[str, Any] | None] = [reread]
    args = (authors, [True], True, changed)
    assert hybrid.review_not_needed(request, *args, changed[1:]) is None
    assert hybrid.review_not_needed(request, *args, []) is not None
    assert hybrid.review_not_needed("Aggiorna i test", *args, changed[1:]) is not None


def test_a_request_with_a_constraint_is_always_reviewed() -> None:
    reread = {"reread": True}
    for request in (
        "Si può aggiungere un'attività fatta solo di spazi.",
        "Ogni giorno iniziato va pagato, e si paga almeno un giorno.",
        "Toglie 5 € dal preventivo (mai sotto zero).",
        "Non si può abbonare due volte lo stesso mese.",
        "Con data non valida risponde 400.",
    ):
        assert hybrid.review_not_needed(request, [reread], [True], True) is None, request
    for request in (
        "Il filtro «Da fare» mostra anche le attività completate.",
        "Il report dei ricavi del mese non toglie i rimborsi.",
        "Aggiungi un pulsante «Elimina completate».",
    ):
        assert hybrid.review_not_needed(request, [reread], [True], True) is not None, request


async def test_a_second_block_like_an_existing_one_can_be_added(
    client: httpx.AsyncClient,
    provider: FakeProvider,
    php_project: Path,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    switch_on(monkeypatch)
    fake_sandbox(monkeypatch, 0, "No syntax errors detected")
    team = await _table(client, php_project)
    line = (php_project / "action.php").read_text().split("\n")[1]
    edit = {"file": "action.php", "inizio": 2, "fine": 2, "istruzioni": "aggiungi una copia"}
    provider.turns = [
        plan(("Max", "Aggiungi la funzione"), ("Vera", "Rivedi")),
        answer({"cosa": ["total"]}),
        answer({"contratto": "", "modifiche": [edit]}),
        code(f"{line}\n{line.replace('total', 'other')}\n{line.replace('total', 'third')}\n{line}"),
        answer({"correzioni": []}),
        text_turn("Va bene.\nESITO: OK"),
        text_turn("Riepilogo."),
    ]  # fmt: skip
    events = parse_sse(
        (await client.post(f"/teams/{team['id']}/runs", json={"request": "Sistema"})).text
    )
    done = next(d for n, d in events if n == "task_done")
    assert "1 scritte da" in done["output"]


def test_claude_code_gets_the_requested_effort() -> None:
    claude = CliAgentProvider("claude_code", "claude", "Claude")
    assert "--effort" not in claude._args("claude", "m", "s", "p", in_workspace=False)
    token = EFFORT.set("low")
    try:
        args = claude._args("claude", "m", "s", "p", in_workspace=False)
    finally:
        EFFORT.reset(token)
    assert args[args.index("--effort") + 1] == "low"


async def test_a_skipped_review_closes_the_job_without_calling_a_model(
    client: httpx.AsyncClient,
    provider: FakeProvider,
    php_project: Path,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    switch_on(monkeypatch)
    fake_sandbox(monkeypatch, 0, "No syntax errors detected")
    monkeypatch.setattr(hybrid, "review_not_needed", lambda *_: "Saltata.\n\nESITO: OK")
    team = await _table(client, php_project)
    edit = {"file": "action.php", "inizio": 2, "fine": 2, "istruzioni": "somma"}
    provider.turns = [
        plan(("Max", "Correggi il totale"), ("Vera", "Rivedi")),
        answer({"cosa": ["total"]}),
        answer({"contratto": "", "modifiche": [edit]}),
        code("function total($a, $b) { return $a + $b; }"),
        answer({"correzioni": []}),
        text_turn("Riepilogo."),  # nessun turno per Vera
    ]  # fmt: skip
    events = parse_sse(
        (await client.post(f"/teams/{team['id']}/runs", json={"request": "Sistema"})).text
    )
    done = [d for n, d in events if n == "task_done"]
    assert [d["status"] for d in done] == ["done", "done"]
    assert done[1]["output"].startswith("Saltata") and done[1]["model"] is None
    assert next(d for n, d in events if n == "review")["ok"] is True
    assert not provider.turns  # il riepilogo ha usato l'ultimo turno


def test_only_one_line_past_the_end_is_forgiven() -> None:
    def fit(start: int, end: int, content: str = "a\nb\n") -> tuple[int, int, bool]:
        edit, append = hybrid.fit_to_file(hybrid.Edit("x.ts", "i", start, end), content)
        return edit.start, edit.end, append

    assert fit(1, 2) == (1, 2, False)
    assert fit(1, 3) == (1, 2, False)  # ha contato anche l'a capo finale
    assert fit(3, 3) == (3, 3, True)  # «aggiungi in fondo»
    assert fit(1, 4) == (1, 4, False)  # numeri sbagliati davvero: li rifiuta il controllo
    assert fit(1, 1, "") == (1, 1, False)


@pytest.mark.parametrize(
    ("start", "written", "expected"),
    [
        (2, "function total() {}", "<?php\nfunction total() {}\n"),
        (3, "function other() {}", None),
    ],
)  # fmt: skip
async def test_an_edit_that_counts_the_final_newline_is_kept(
    client: httpx.AsyncClient,
    provider: FakeProvider,
    php_project: Path,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    start: int,
    written: str,
    expected: str | None,
) -> None:
    switch_on(monkeypatch)
    calls = fake_sandbox(monkeypatch, 0, "No syntax errors detected")
    team = await _table(client, php_project)
    before = (php_project / "action.php").read_text()  # 2 righe
    edit = {"file": "action.php", "inizio": start, "fine": 3, "istruzioni": "x"}
    provider.turns = [
        plan(("Max", "Correggi"), ("Vera", "Rivedi")),
        answer({"cosa": ["total"]}),
        answer({"contratto": "", "modifiche": [edit]}),
        code(written),
        answer({"correzioni": []}),
        text_turn("Va bene.\nESITO: OK"),
        text_turn("Riepilogo."),
    ]
    events = parse_sse(
        (await client.post(f"/teams/{team['id']}/runs", json={"request": "Sistema"})).text
    )
    done = next(d for n, d in events if n == "task_done")
    assert "1 scritte da" in done["output"] and "Da fare: niente" in done["output"]
    assert calls[-1]["overlay"]["action.php"] == (expected or f"{before}{written}\n")


def test_a_copy_of_the_lines_nearby_is_not_the_requested_edit() -> None:
    after = ["", "const b = book();", "const r = get();", "equal(r.status);", "equal(r.body);"]
    content = "\n".join(["test {", "old();", "cancel();", *after, "}"])
    edit = hybrid.Edit("a.test.ts", "annullata", 2, 3)

    def copied(code: str) -> bool:
        return hybrid.copies_neighbours(edit, content, code)

    assert copied("\n".join(after))
    assert copied("\n".join(f"  {line}" for line in after))  # il rientro non conta
    assert not copied("\n".join([*after, "cancel(b);"]))  # c'è qualcosa di suo
    assert not copied("equal(r.status);\nequal(r.body);")  # troppo corto per dirlo
    assert not copied("const b = book();\ncancel(b);\nconst r = get();\nequal(r.status);")
    same = hybrid.Edit("a.test.ts", "tieni", 4, 8)
    assert not hybrid.copies_neighbours(same, content, "\n".join(after))  # è il pezzo stesso


async def test_a_writer_that_copies_the_lines_nearby_tries_again(
    client: httpx.AsyncClient,
    provider: FakeProvider,
    php_project: Path,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    switch_on(monkeypatch)
    calls = fake_sandbox(monkeypatch, 0, "No syntax errors detected")
    team = await _table(client, php_project)
    nearby = "\n".join(f"function f{n}() {{}}" for n in range(4))
    (php_project / "action.php").write_text(f"<?php\nfunction total() {{}}\n{nearby}\n")
    edit = {"file": "action.php", "inizio": 2, "fine": 2, "istruzioni": "somma"}
    provider.turns = [
        plan(("Max", "Correggi il totale"), ("Vera", "Rivedi")),
        answer({"cosa": ["total"]}),
        answer({"contratto": "", "modifiche": [edit]}),
        code(nearby),
        code("function total() { return 1; }"),
        answer({"correzioni": []}),
        text_turn("Va bene.\nESITO: OK"),
        text_turn("Riepilogo."),
    ]  # fmt: skip
    events = parse_sse(
        (await client.post(f"/teams/{team['id']}/runs", json={"request": "Sistema"})).text
    )
    done = next(d for n, d in events if n == "task_done")
    assert "1 scritte da" in done["output"]
    assert any("hai ricopiato" in c["messages"][-1].content for c in provider.calls)
    expected = f"<?php\nfunction total() {{ return 1; }}\n{nearby}\n"
    assert calls[-1]["overlay"]["action.php"] == expected


async def test_the_reviewer_is_told_which_existing_tests_were_rewritten(
    client: httpx.AsyncClient,
    provider: FakeProvider,
    php_project: Path,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    switch_on(monkeypatch)
    fake_sandbox(monkeypatch, 0, "No syntax errors detected")
    team = await _table(client, php_project)
    (php_project / "tests").mkdir(exist_ok=True)
    (php_project / "tests/total_test.php").write_text("<?php\nassert(total(2, 1) === 1);\n")
    edit = {"file": "tests/total_test.php", "inizio": 2, "fine": 2, "istruzioni": "somma"}
    provider.turns = [
        plan(("Max", "Correggi il totale"), ("Vera", "Rivedi")),
        answer({"cosa": ["total"]}),
        answer({"contratto": "", "modifiche": [edit]}),
        code("assert(total(2, 1) === 3);"),
        answer({"correzioni": []}),
        text_turn("Va bene.\nESITO: OK"),
        text_turn("Riepilogo."),
    ]  # fmt: skip
    events = parse_sse(
        (await client.post(f"/teams/{team['id']}/runs", json={"request": "Sistema"})).text
    )
    notices = [d["data"]["text"] for n, d in events if n == "task_event" and d["event"] == "notice"]
    assert any(t.startswith("Test esistenti riscritti (tests/total_test.php)") for t in notices)
    warned = [
        c for c in provider.calls
        if "ha riscritto controlli che c'erano già in tests/total_test.php"
        in "".join(m.content for m in c["messages"])
    ]  # fmt: skip
    assert len(warned) == 1  # solo chi rivede


async def test_who_plans_reads_the_readme(
    client: httpx.AsyncClient,
    provider: FakeProvider,
    php_project: Path,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    switch_on(monkeypatch)
    fake_sandbox(monkeypatch, 0, "No syntax errors detected")
    (php_project / "README.md").write_text(
        "- Il totale somma i due importi.\n- Il colore è verde.\n"
    )
    team = await _table(client, php_project)
    edit = {"file": "action.php", "inizio": 2, "fine": 2, "istruzioni": "somma"}
    provider.turns = [
        plan(("Max", "Correggi il totale"), ("Vera", "Rivedi")),
        answer({"cosa": ["total"]}),
        answer({"contratto": "", "modifiche": [edit]}),
        code("function total($a, $b) { return $a + $b; }"),
        answer({"correzioni": []}),
        text_turn("Va bene.\nESITO: OK"),
        text_turn("Riepilogo."),
    ]  # fmt: skip
    await client.post(
        f"/teams/{team['id']}/runs", json={"request": "Il totale sottrae gli importi"}
    )
    coordinator, _, architect, *_ = provider.calls
    assert architect["messages"][0].content == hybrid.PLAN_SYSTEM
    for call in (coordinator, architect):
        assert "Il totale somma i due importi." in call["messages"][-1].content
    # Il coordinatore riceve solo la regola che riguarda la richiesta, l'architetto tutto.
    assert "verde" not in coordinator["messages"][-1].content
    assert "verde" in architect["messages"][-1].content
