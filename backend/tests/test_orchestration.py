"""Orchestration Engine: grafo dei compiti e corsie di parallelismo."""

import asyncio

from app.agents.auto import Rung
from app.orchestration.graph import TaskGraph
from app.orchestration.lanes import Lanes


def test_tasks_start_when_their_dependencies_have_a_result() -> None:
    graph: TaskGraph[str] = TaskGraph()
    analysis = graph.add()
    fix = graph.add([analysis])
    docs = graph.add()  # indipendente: parte subito, in parallelo all'analisi
    review = graph.add([fix, docs])
    assert graph.ready() == [analysis, docs]
    assert graph.ready() == []  # già in corso
    graph.finish(analysis, "causa trovata")
    assert graph.ready() == [fix]
    graph.finish(docs, "ok")
    graph.finish(fix, "errore")  # anche un errore sblocca chi aspetta: saprà cosa è successo
    assert graph.ready() == [review]
    graph.finish(review, "ok")
    assert graph.finished and graph.ordered() == ["causa trovata", "errore", "ok", "ok"]


def test_bad_dependencies_are_dropped_and_tasks_can_be_added_while_working() -> None:
    graph: TaskGraph[str] = TaskGraph()
    first = graph.add([0, 5, -1])  # sé stesso, inesistente, negativo: niente attese infinite
    assert graph.depends[first] == ()
    graph.finish(graph.ready()[0], "fatto")
    # Ripresa: un compito già finito entra con il suo risultato e non riparte.
    done = graph.add([first], result="già fatto")
    extra = graph.add([done])  # giro di revisione aggiunto durante il lavoro
    assert graph.ready() == [extra]


def test_closing_the_waiting_tasks_when_the_budget_runs_out() -> None:
    graph: TaskGraph[str] = TaskGraph()
    a = graph.add()
    b = graph.add([a])
    c = graph.add([a])
    graph.ready()
    assert graph.close_waiting() == [b, c]
    assert not graph.finished  # «a» è ancora in corso
    graph.finish(a, "ok")
    assert graph.finished and graph.ready() == []


async def test_lanes_queue_local_models_per_server_and_let_cloud_run_in_parallel() -> None:
    lanes = Lanes(lambda ref: "gpu2" if ref.startswith("big") else "gpu1")
    local = Rung("qwen3:8b", None, False)
    other = Rung("big:70b", None, False)
    assert lanes.lock_for(Rung("kimi:cloud", None, True)) is None
    assert lanes.lock_for(local) is lanes.lock_for(Rung("gemma3:12b", None, False))
    assert lanes.lock_for(local) is not lanes.lock_for(other)
    lock = lanes.lock_for(local)
    assert isinstance(lock, asyncio.Lock)


async def test_a_generic_agent_works_as_the_project_specialist_with_the_same_tools(
    sessionmaker,
    tmp_path,  # noqa: ANN001
) -> None:
    import uuid

    from app.agents.specialists import get_specialist, load_registry, seed_specialists
    from app.db.models import Workspace
    from app.orchestration.assign import best_specialist

    async with sessionmaker() as session:
        await seed_specialists(session)
        await load_registry(session)
    workspace = Workspace(id=uuid.uuid4(), name="demo", root_path=str(tmp_path))
    angular = get_specialist("angular")
    assert angular is not None and angular.base_profile == "coding"

    chosen = best_specialist("coding", workspace, ["angular"], "Correggi il componente")
    assert chosen.chosen and chosen.specialist is angular and "stack" in chosen.reason
    # Profilo di base diverso (research non modifica il codice): resta com'è.
    kept = best_specialist("research", workspace, ["angular"], "Cerca la documentazione")
    assert not kept.chosen and kept.specialist is not None and kept.specialist.slug == "research"
    # Già uno specialista, o niente workspace: nessun cambio.
    assert not best_specialist("react", workspace, ["angular"], "x").chosen
    assert not best_specialist("coding", None, ["angular"], "x").chosen


def test_handoff_parsing_and_verification_rules() -> None:
    from app.orchestration.handoff import parse_handoff
    from app.orchestration.verify import Command, verify

    text = "Lavoro.\n\n**## Consegna**\n- **Fatto:** niente di rotto\n- File: nessuno\n"
    assert parse_handoff("## Consegna\n- Fatto: ok\n- File: `a.py`; b.py\n- Da fare: niente") == {
        "done": "ok", "files": ["a.py", "b.py"], "todo": ""}  # fmt: skip
    assert parse_handoff("Nessuna sezione.") is None
    assert parse_handoff(text.replace("**## Consegna**", "## Consegna")) == {
        "done": "niente di rotto", "files": []}  # fmt: skip

    run = Command("npm test", 1, "failed")
    rerun = Command("npm test", 0)
    assert verify(True, [run, rerun]).status == "verified"  # conta l'ultima esecuzione
    assert verify(True, [rerun, run]).status == "contradicted"
    assert verify(True, [Command("ls src", 0)]).status == "approved"  # non è una verifica
    assert verify(False, [rerun]).status == "rejected"
    assert verify(None, []).status == "unreviewed"
    # Non approvato o scaduto in attesa: non è una prova (né a favore né contro).
    unrun = verify(True, [Command("npm run build", None, "rejected")])
    missing = verify(True, [Command("npm test", 127, "failed")])  # npm assente nella sandbox
    assert missing.status == "approved" and "non eseguibile (uscita 127" in missing.evidence[0]
    assert unrun.status == "approved" and unrun.evidence == [
        "$ npm run build → non eseguito (rejected)"
    ]


def test_only_commands_that_run_a_check_are_evidence() -> None:
    """Dal run vero: guardare i file dei test non è testare."""
    from app.orchestration.verify import Command, is_check, verify

    for command in (
        "ls tests/", "pwd && ls -la tests", "find / -name pricing-smoke-test.php | head -20",
        "sed -n '1,30p' tests/pricing-smoke-test.php", "grep -n product tests/a.php",
        "cat Makefile",
    ):  # fmt: skip
        assert not is_check(command), command
    for command in (
        "php -l views/admin-page.php", "php tests/pricing-smoke-test.php", "npm run typecheck",
        "cd app && npm test", "./vendor/bin/phpunit", "CI=1 npx vitest run", "uv run pytest -q",
        "make check", "python -m unittest", "go test ./...", "./gradlew build",
    ):  # fmt: skip
        assert is_check(command), command

    good = Command("php tests/t.php", 0)
    # Un'esplorazione andata a vuoto non contraddice il test che passa.
    assert verify(True, [good, Command("ls x && grep y tests/", 2, "failed")]).status == "verified"
    # Il test fallito e poi rilanciato con successo, scritto in un altro modo.
    first = Command('php /work/tests/t.php; echo "EXIT=$?"', 1, "failed")
    assert verify(True, [first, good]).status == "verified"
    assert verify(True, [good, first]).status == "contradicted"
    # Insieme a un grep non si sa chi abbia fallito: non è una prova.
    assert verify(True, [Command("php -l a.php && grep X a.php", 1, "failed")]).status == "approved"
    assert verify(True, [Command("npm test 2>&1 | tail -5", 0)]).status == "verified"


def test_handoff_files_without_the_comments_around_them() -> None:
    from app.orchestration.handoff import parse_handoff

    def files(line: str) -> object:
        return (parse_handoff(f"## Consegna\n- File: {line}\n") or {}).get("files")

    assert files("`README.md` (lettura), `tests/t.py` (per la forma di `Ordine`)") == [
        "README.md", "tests/t.py",
    ]  # fmt: skip
    assert files("letti a/b.py, proposto nuovo c.py (creati, da approvare)") == ["a/b.py", "c.py"]
    assert files("a.py, Dockerfile; docs/il mio file.md") == [
        "a.py", "Dockerfile", "docs/il mio file.md",
    ]  # fmt: skip
    assert files("nessuno") == []


def test_the_whole_suite_passing_later_replaces_an_earlier_filtered_run() -> None:
    """Visto dal vivo: un filtro senza corrispondenze esce 1, poi tutti i test passano."""
    from app.orchestration.verify import Command, verify

    filtered = Command("npm test -- --testPathPattern=budget", 1, "failed")
    whole = Command("npm test", 0)
    assert verify(True, [filtered, whole]).status == "verified"
    assert verify(True, [whole, filtered]).status == "contradicted"  # l'ultimo è il filtrato
    lint = Command("npm run lint", 1, "failed")
    assert verify(True, [filtered, lint, whole]).status == "contradicted"  # altro controllo
