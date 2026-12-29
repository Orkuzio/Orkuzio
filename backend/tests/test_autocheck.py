"""Verifiche vere: `php -l` sulle modifiche proposte, eseguito dal tavolo prima della revisione.

Visto dal vivo: ogni lavoro finiva «approvato senza prove» e la revisione inventava verifiche
(«validati con php -l»). La sandbox qui è simulata; la prova vera usa Docker e php-cli."""

from pathlib import Path

import httpx
import pytest

from app.config import Settings
from app.sandbox import autocheck, runner, test_output
from tests.conftest import FakeProvider, parse_sse, tool_turn
from tests.test_team import plan, text_turn


def test_a_php_project_gets_the_php_sandbox(tmp_path: Path) -> None:
    (tmp_path / "views").mkdir()
    (tmp_path / "views" / "a.php").write_text("<?php echo 1;")
    stack = runner.detect_stack(tmp_path)
    assert stack is not None and stack.name == "php" and stack.image == "wordpress:latest"
    (tmp_path / "package.json").write_text("{}")
    assert runner.detect_stack(tmp_path).name == "node"  # type: ignore[union-attr]


@pytest.fixture
def php_project(tmp_path: Path, settings: Settings) -> Path:
    root = tmp_path / "plugin"
    root.mkdir()
    (root / "action.php").write_text("<?php\nfunction total($a, $b) { return $a - $b; }\n")
    settings.workspace_roots = [str(tmp_path)]
    return root


def fake_sandbox(monkeypatch: pytest.MonkeyPatch, exit_code: int, output: str) -> list[dict]:
    calls: list[dict] = []

    async def run(workspace_id, root, argv, overlay=None, limit_s=0):  # noqa: ANN001, ANN202
        calls.append({"argv": argv, "overlay": dict(overlay or {})})
        return runner.SandboxResult(exit_code, output, 210)

    monkeypatch.setattr(runner, "docker_available", lambda: True)
    monkeypatch.setattr(runner, "run", run)
    return calls


async def _run(client: httpx.AsyncClient, provider: FakeProvider, root: Path, review: str) -> tuple:
    ws = (await client.post("/workspaces", json={"name": "p", "root_path": str(root)})).json()
    team = (await client.post("/teams", json={"name": "T", "workspace_id": ws["id"]})).json()
    provider.turns = [
        plan(("Max", "Correggi il totale"), ("Vera", "Rivedi")),
        tool_turn("propose_edit", path="action.php", old_text="$a - $b", new_text="$a + $b"),
        text_turn("Corretto.\n\n## Consegna\n- Fatto: somma\n- File: action.php\n"
                  "- Verifiche: nessuna\n- Da fare: niente"),
        text_turn(review),
        text_turn("Riepilogo."),
    ]  # fmt: skip
    events = parse_sse(
        (await client.post(f"/teams/{team['id']}/runs", json={"request": "Sistema"})).text
    )
    return team, events


async def test_the_table_lints_proposed_php_before_the_review(
    client: httpx.AsyncClient,
    provider: FakeProvider,
    php_project: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = fake_sandbox(monkeypatch, 0, "No syntax errors detected in action.php")
    team, events = await _run(client, provider, php_project, "La somma è giusta.\nESITO: OK")
    [call] = calls
    assert call["argv"][-1] == "action.php" and "$a + $b" in call["overlay"]["action.php"]
    vera = next(c for c in provider.calls if "Da rivedere (solo fatti" in c["messages"][-1].content)
    assert "php -l action.php" in vera["messages"][-1].content  # il revisore vede la prova
    [checked] = [d for n, d in events if n == "verification"]
    assert checked["status"] == "verified"
    assert checked["evidence"] == ["$ php -l action.php → uscita 0"]
    notices = [d["data"]["text"] for n, d in events if n == "task_event" and d["event"] == "notice"]
    assert notices == ["Verifica automatica: php -l action.php → nessun errore di sintassi"]


async def test_a_syntax_error_contradicts_an_ok_review(
    client: httpx.AsyncClient,
    provider: FakeProvider,
    php_project: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_sandbox(monkeypatch, 1, "PHP Parse error: syntax error in action.php on line 2")
    _, events = await _run(client, provider, php_project, "Va bene.\nESITO: OK")
    [checked] = [d for n, d in events if n == "verification"]
    assert checked["status"] == "contradicted"  # l'OK a lettura non basta contro la prova


def test_only_tests_that_run_with_plain_php_are_picked(tmp_path: Path) -> None:
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "pricing-smoke-test.php").write_text("<?php echo 1;")
    (tmp_path / "tests" / "CartTest.php").write_text("<?php class CartTest extends TestCase {}")
    (tmp_path / "tests" / "bootstrap.php").write_text("<?php")
    (tmp_path / "latest.php").write_text("<?php")
    overlay = {"tests/new-test.php": "<?php echo 2;"}
    assert autocheck.standalone_tests(str(tmp_path), overlay) == [
        "tests/new-test.php",
        "tests/pricing-smoke-test.php",
    ]


def fake_tests(monkeypatch: pytest.MonkeyPatch, *, broken_before: bool) -> None:
    """Il test fallisce con le modifiche (e anche senza, se `broken_before`)."""

    async def run(workspace_id, root, argv, overlay=None, limit_s=0):  # noqa: ANN001, ANN202
        fails = argv[0] == "php" and (bool(overlay) or broken_before)
        output = "Fatal error: Call to undefined function absint()" if fails else "ok"
        return runner.SandboxResult(255 if fails else 0, output, 100)

    monkeypatch.setattr(runner, "docker_available", lambda: True)
    monkeypatch.setattr(runner, "run", run)


async def test_a_broken_test_goes_back_to_the_author_even_with_an_ok_review(
    client: httpx.AsyncClient,
    provider: FakeProvider,
    php_project: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    (php_project / "tests").mkdir()
    (php_project / "tests" / "total-test.php").write_text("<?php require 'action.php';")
    fake_tests(monkeypatch, broken_before=False)
    _, events = await _run(client, provider, php_project, "Va bene.\nESITO: OK")
    review = next(d for n, d in events if n == "review")
    assert review["ok"] is False
    assert "php tests/total-test.php → uscita 255" in review["feedback"]
    assert "absint" in review["feedback"]
    notices = [d["data"]["text"] for n, d in events if n == "task_event" and d["event"] == "notice"]
    assert "Test del progetto: php tests/total-test.php → fallisce con le modifiche" in notices


async def test_a_test_that_was_already_broken_is_not_blamed_on_the_changes(
    client: httpx.AsyncClient,
    provider: FakeProvider,
    php_project: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    (php_project / "tests").mkdir()
    (php_project / "tests" / "total-test.php").write_text("<?php require 'action.php';")
    fake_tests(monkeypatch, broken_before=True)
    _, events = await _run(client, provider, php_project, "Va bene.\nESITO: OK")
    assert next(d for n, d in events if n == "review")["ok"] is True


def test_only_a_real_npm_test_script_counts() -> None:
    assert autocheck.has_npm_test('{"scripts": {"test": "node --test tests/"}}')
    assert not autocheck.has_npm_test(
        '{"scripts": {"test": "echo \\"Error: no test specified\\" && exit 1"}}'
    )
    assert not autocheck.has_npm_test('{"scripts": {}}')
    assert not autocheck.has_npm_test("non è json")


async def test_npm_test_runs_on_proposed_changes_and_a_failure_goes_back(
    client: httpx.AsyncClient,
    provider: FakeProvider,
    php_project: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Visto nel benchmark: progetti Node approvati «a vista» che rompevano i test del progetto."""
    (php_project / "package.json").write_text('{"scripts": {"test": "node --test"}}')
    calls: list[dict] = []

    async def run(workspace_id, root, argv, overlay=None, limit_s=0):  # noqa: ANN001, ANN202
        calls.append({"argv": argv, "overlay": dict(overlay or {})})
        fails = argv[0] == "npm" and bool(overlay)  # `php -l` (prima) passa
        return runner.SandboxResult(1 if fails else 0, "✖ total adds" if fails else "ok", 100)

    monkeypatch.setattr(runner, "docker_available", lambda: True)
    monkeypatch.setattr(runner, "run", run)
    _, events = await _run(client, provider, php_project, "Va bene.\nESITO: OK")
    npm = [c for c in calls if c["argv"][0] == "npm"]
    assert npm[0]["argv"] == ["npm", "test", "--silent"] and npm[0]["overlay"]
    review = next(d for n, d in events if n == "review")
    assert review["ok"] is False and "npm test → uscita 1" in review["feedback"]


TAP = """TAP version 13
# file:///work/src/a.ts:4
# import { Booking } from "./types.ts";
# SyntaxError: The requested module './types.ts' does not provide an export named 'Booking'
#     at ModuleJob._instantiate (node:internal/modules/esm/module_job:226:21)
# Subtest: one invoice
not ok 1 - one invoice
  ---
  duration_ms: 0.14
  type: 'test'
  location: '/work/tests/csv.test.ts:25:1'
  failureType: 'testCodeFailure'
  error: |-
    Expected values to be strictly equal:
  code: 'ERR_ASSERTION'
  expected: 'riga'
  actual: |-
    intestazione
    riga
  operator: 'strictEqual'
  stack: |-
    TestContext.<anonymous> (file:///work/tests/csv.test.ts:56:10)
    Test.run (node:internal/test_runner/test:1101:12)
  ...
not ok 2 - in futuro # TODO
  ---
  duration_ms: 0.1
  ...
# Subtest: due posti
ok 3 - due posti
  ---
  duration_ms: 0.55
  ...
1..3
""" + "\n".join(f"# {name} 1" for name in (
    "tests", "suites", "pass", "fail", "cancelled", "skipped", "todo", "duration_ms"
))  # fmt: skip


def test_failures_say_what_the_test_expected() -> None:
    text = test_output.failures(TAP)
    assert "not ok 1 - one invoice" in text and "intestazione" in text
    assert "SyntaxError" in text and "import { Booking }" in text
    for noise in ("due posti", "in futuro", "node:internal", "duration_ms", "/work/"):
        assert noise not in text
    assert test_output.failing_files(TAP) == ["tests/csv.test.ts"]


def test_failures_in_other_formats_and_too_many() -> None:
    php = "\n".join([*(f"ok - {i}" for i in range(40)), "FAIL - totale: atteso 3", "fine"])
    text = test_output.failures(php)
    assert "atteso 3" in text and "ok - 5" not in text
    assert test_output.failures("a\nb") == "a\nb"
    many = "\n".join(f"not ok {i} - caso {i}\n  ---\n  error: '{'x' * 500}'\n  ..."
                     for i in range(20))  # fmt: skip
    text = test_output.failures(many)
    assert len(text) < test_output.FAILURES_CHARS + 600
    assert "e altri 16" in text and "caso 19" in text


async def test_a_round_without_changes_does_not_hide_broken_tests(
    client: httpx.AsyncClient,
    provider: FakeProvider,
    php_project: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Visto nel benchmark: chi corregge non propone niente, i test non si rieseguono e il
    revisore approva con 4 test falliti."""
    (php_project / "package.json").write_text('{"scripts": {"test": "node --test"}}')

    async def run(workspace_id, root, argv, overlay=None, limit_s=0):  # noqa: ANN001, ANN202
        fails = argv[0] == "npm" and bool(overlay)
        return runner.SandboxResult(1 if fails else 0, TAP if fails else "ok", 100)

    monkeypatch.setattr(runner, "docker_available", lambda: True)
    monkeypatch.setattr(runner, "run", run)
    ws = (
        await client.post("/workspaces", json={"name": "p", "root_path": str(php_project)})
    ).json()
    team = (await client.post("/teams", json={"name": "T", "workspace_id": ws["id"]})).json()
    done = "\n\n## Consegna\n- Fatto: x\n- File: nessuno\n- Verifiche: nessuna\n- Da fare: niente"
    provider.turns = [
        plan(("Max", "Correggi il totale"), ("Vera", "Rivedi")),
        tool_turn("propose_edit", path="action.php", old_text="$a - $b", new_text="$a + $b"),
        text_turn("Corretto." + done),
        text_turn("Va bene.\nESITO: OK"),
        text_turn("Non trovo la causa." + done),
        text_turn("Va bene.\nESITO: OK"),
        text_turn("Non trovo la causa." + done),
        text_turn("Va bene.\nESITO: OK"),
        text_turn("Riepilogo."),
    ]
    events = parse_sse(
        (await client.post(f"/teams/{team['id']}/runs", json={"request": "Sistema"})).text
    )
    reviews = [d for n, d in events if n == "review"]
    assert [r["ok"] for r in reviews] == [False, False, False]
    assert "one invoice" in reviews[0]["feedback"] and "intestazione" in reviews[0]["feedback"]
    assert "solo test nuovi" in reviews[0]["feedback"]
    seen = [c["messages"][-1].content for c in provider.calls]
    assert any("Correzioni richieste" in text and "one invoice" in text for text in seen)
