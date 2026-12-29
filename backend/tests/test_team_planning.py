"""Piano per le richieste precise, coordinatore in Auto, correzioni dal gradino più forte."""

import json
import uuid
from pathlib import Path
from types import SimpleNamespace

import httpx

from app.agents.auto import Rung
from app.config import Settings
from app.llm.base import ProviderError
from app.services.team.planning import (
    ALL_POINTS,
    PlannedTask,
    coordinator_rung,
    mentioned_files,
    planning_messages,
    simplify_plan,
)
from app.services.team.prompts import ACT_RULE, summary_prompt, task_prompt
from app.services.team.review import is_review, replan_messages
from app.services.team.runner import correction_ladder, outcome_header
from app.services.team.setup import default_team
from tests.conftest import FakeProvider, parse_sse, tool_turn
from tests.test_team import plan, project, text_turn  # noqa: F401 — project è una fixture

KNOWN = ["action.php", "views/form.php", "js/cart.js", "README.md"]
REQUEST = (
    "Correggi il plugin: calcola il prezzo lato server, aggiungi il nonce, togli gli error_log "
    "e fai l'escape dei meta in action.php:522-531 e in form.php."
)


def _agent(name: str, edit: bool) -> SimpleNamespace:
    return SimpleNamespace(id=uuid.uuid4(), name=name, can_edit=edit, profile="generic")


def _task(agent: SimpleNamespace, text: str, after: tuple[int, ...] = ()) -> PlannedTask:
    return PlannedTask(agent, SimpleNamespace(name="s"), text, after, criteria=f"ok {text}")  # type: ignore[arg-type]


def test_mentioned_files_finds_paths_and_bare_names() -> None:
    assert mentioned_files(REQUEST, "/x", KNOWN) == ["action.php", "views/form.php"]
    assert mentioned_files("Migliora la home del sito", "/x", KNOWN) == []
    assert mentioned_files("Sistema altro.php", "/x", KNOWN) == []  # non esiste nel progetto
    assert mentioned_files(REQUEST, None, KNOWN) == []


def test_simplify_plan_drops_analysis_and_merges_the_same_editor() -> None:
    """Visto dal vivo: Leo analizza (e inventa), Max riceve tre compiti paralleli, un punto
    della richiesta si perde."""
    leo, max_, vera = _agent("Leo", False), _agent("Max", True), _agent("Vera", False)
    plan = [
        _task(leo, "Analizza"),
        _task(max_, "Prezzo lato server", (0,)),
        _task(max_, "Nonce", (0,)),
        _task(vera, "Rivedi", (1, 2)),
    ]
    simple = simplify_plan(plan)
    assert [t.agent.name for t in simple] == ["Max", "Vera"]
    fix, review = simple
    assert fix.depends_on == () and review.depends_on == (0,)
    assert fix.instruction == "Prezzo lato server\n\nNonce" + ALL_POINTS
    assert fix.criteria == "ok Prezzo lato server\nok Nonce"
    assert review.instruction == "Rivedi"


def test_simplify_plan_without_editors_keeps_the_plan() -> None:
    leo, vera = _agent("Leo", False), _agent("Vera", False)
    plan = [_task(leo, "Analizza"), _task(vera, "Rivedi", (0,))]
    assert simplify_plan(plan) is plan


def test_a_review_given_to_an_editor_is_still_a_review() -> None:
    """Visto dal vivo: «Rivedi le modifiche…» a Bruno, che può modificare: nessun controllo."""
    max_, bruno = _agent("Max", True), _agent("Bruno", True)
    plan = [
        _task(max_, "Modifica il file"),
        _task(bruno, "Rivedi le modifiche a a.php", (0,)),
        _task(bruno, "Rivedi e correggi a.php", (0,)),
        _task(bruno, "Aggiorna i test", (0,)),
        _task(bruno, "Rivedi il codice"),  # non dipende da nessuno
    ]
    assert [is_review(i, plan) for i in range(len(plan))] == [False, True, False, False, False]
    simple = simplify_plan(plan[:2])
    assert [t.instruction for t in simple] == ["Modifica il file" + ALL_POINTS, plan[1].instruction]


def test_coordinator_in_auto_is_the_strongest_local_rung() -> None:
    qwen = Rung("@ollama/qwen3:8b", False, False)
    qwen_think = Rung("@ollama/qwen3:8b", True, False)
    mistral = Rung("@ollama/mistral-small:24b", None, False)
    claude = Rung("@claude-code/opus", None, True)
    assert coordinator_rung([qwen, qwen_think, mistral, claude]) == mistral
    assert coordinator_rung([qwen, qwen_think]) == qwen
    assert coordinator_rung([claude]) == claude
    # Con i benchmark: il migliore, non l'ultimo (visto dal vivo: un 4B in fondo alla scala).
    small = Rung("@ollama/tev:4b", None, False)
    scores = {
        "qwen3:8b": {"passed": 6, "seconds": 5},
        "mistral-small:24b": {"passed": 5, "seconds": 14},
        "tev:4b": {"passed": 0, "seconds": 0},
    }
    assert coordinator_rung([qwen, mistral, small, claude], scores) == qwen
    # Il piano si vuole veloce: tra i quasi migliori (al massimo una prova in meno) il più rapido.
    big = Rung("@ollama/bonsai-2:27b", None, False)
    fast = Rung("@ollama/mimo-v2.6:9b-q8_0", None, False)
    scores = {
        "bonsai-2:27b": {"passed": 8, "seconds": 36},
        "mimo-v2.6:9b-q8_0": {"passed": 7, "seconds": 8},
        "qwen3:8b": {"passed": 6, "seconds": 5},
    }
    assert coordinator_rung([big, fast, qwen], scores) == fast


def test_a_correction_round_starts_from_the_strongest_rung() -> None:
    """Visto dal vivo: salendo di un gradino a giro, i giri finivano prima di arrivare al
    modello che ce la faceva."""
    ladder = [
        Rung("@ollama/qwen3:8b", False, False),
        Rung("@ollama/qwen3:8b", True, False),
        Rung("@ollama/mistral-small:24b", None, False),
        Rung("@claude-code/opus", None, True),
    ]
    assert correction_ladder(ladder) == ladder[::-1]
    assert correction_ladder(ladder[:1]) == ladder[:1]


async def test_a_precise_request_skips_the_analysis_in_a_real_run(
    client: httpx.AsyncClient,
    provider: FakeProvider,
    project: Path,  # noqa: F811
) -> None:

    ws = (await client.post("/workspaces", json={"name": "E", "root_path": str(project)})).json()
    team = (await client.post("/teams", json={"name": "Squadra", "workspace_id": ws["id"]})).json()
    await client.patch(f"/teams/{team['id']}", json={"coordinator_model": "qwen3:8b"})
    for agent in team["agents"]:
        await client.patch(f"/teams/{team['id']}/agents/{agent['id']}", json={"model": "qwen3:8b"})
    provider.turns = [
        plan(("Leo", "Analizza"), ("Max", "Correggi il totale"), ("Vera", "Rivedi")),
        tool_turn("propose_edit", path="src/budget.ts", old_text="a - b", new_text="a + b"),
        text_turn("Fatto.\n\n## Consegna\n- Fatto: somma\n- File: src/budget.ts\n"
                  "- Verifiche: nessuna\n- Da fare: niente"),
        text_turn("ESITO: OK"),
        text_turn("Riepilogo."),
    ]  # fmt: skip
    request = "In budget.ts la funzione total sottrae: deve sommare."
    events = parse_sse(
        (await client.post(f"/teams/{team['id']}/runs", json={"request": request})).text
    )
    planned = dict(events)["plan"]
    assert [t["agent"] for t in planned["tasks"]] == ["Max", "Vera"]
    assert planned["notes"].startswith("Richiesta precisa (nomina src/budget.ts)")
    assert ALL_POINTS.strip() in planned["tasks"][0]["instruction"]
    assert [n for n, _ in events][-1] == "done"


def test_waiting_tasks_follow_the_new_review_after_a_rejection() -> None:
    from app.orchestration.graph import TaskGraph

    graph: TaskGraph[str] = TaskGraph()
    graph.add()  # 0 piano
    graph.add((0,))  # 1 revisione del piano
    graph.add((0, 1))  # 2 implementa il piano
    graph.add((1,))  # 3 correzione del piano (giro 1)
    graph.add((3,))  # 4 nuova revisione
    for i in (0, 1):
        graph.ready()
        graph.finish(i, "ok")
    assert graph.redirect(1, 4, before=3) == [2]  # i compiti nuovi (3, 4) non si toccano
    assert graph.depends[2] == (0, 4)
    assert graph.ready() == [3]  # l'implementazione aspetta la nuova revisione


def test_the_coordinator_context_fits_the_prompt() -> None:
    from app.llm.base import ChatMessage
    from app.services.team.planning import context_for

    short = [ChatMessage("user", "x" * 300)]
    assert context_for(short, None) == 8192
    long = [ChatMessage("system", "x" * 60_000), ChatMessage("user", "y" * 30_000)]
    assert context_for(long, None) == 36_864  # 30.000 token di prompt + 4.096 per la risposta
    assert context_for(long, 32_768) == 32_768  # non oltre il contesto del modello


async def test_a_rejected_plan_holds_the_implementation_and_a_failed_summary_keeps_the_run(
    client: httpx.AsyncClient,
    provider: FakeProvider,
    project: Path,  # noqa: F811
) -> None:
    """Visto dal vivo: Vera boccia il piano, l'implementazione parte lo stesso in parallelo alla
    correzione; poi la sintesi si interrompe e il lavoro finisce «errore»."""
    ws = (await client.post("/workspaces", json={"name": "E", "root_path": str(project)})).json()
    team = (await client.post("/teams", json={"name": "Squadra", "workspace_id": ws["id"]})).json()
    await client.patch(f"/teams/{team['id']}", json={"coordinator_model": "qwen3:8b"})
    for agent in team["agents"]:
        await client.patch(f"/teams/{team['id']}/agents/{agent['id']}", json={"model": "qwen3:8b"})
    planning = json.dumps({"tasks": [
        {"agent": "Max", "instruction": "Scrivi il piano", "after": []},
        {"agent": "Vera", "instruction": "Rivedi il piano", "after": [1]},
        {"agent": "Max", "instruction": "Implementa il piano", "after": [1, 2]},
    ]})  # fmt: skip
    provider.turns = [
        text_turn(planning),
        text_turn("Piano: niente."),
        text_turn("ESITO: DA CORREGGERE — manca il piano"),
        text_turn("Piano completo."),  # giro 1: correzione (prima dell'implementazione)
        text_turn("ESITO: OK"),  # nuova revisione
        text_turn("Implementato."),  # solo ora l'implementazione
    ]
    original = provider.chat_stream

    def failing_summary(model, messages, **kwargs):  # noqa: ANN001, ANN202, ANN003
        if "Scrivi la risposta finale per l'utente." in messages[-1].content:
            raise ProviderError("Risposta interrotta dopo 1715 token: contesto del modello pieno")
        return original(model, messages, **kwargs)

    provider.chat_stream = failing_summary  # type: ignore[method-assign]
    events = parse_sse(
        (await client.post(f"/teams/{team['id']}/runs", json={"request": "Sistema"})).text
    )
    names = [n for n, _ in events]
    assert names[-1] == "done" and "task_waits" in names
    prompts = [c["messages"][-1].content for c in provider.calls]
    fix = next(i for i, p in enumerate(prompts) if "Correzioni richieste da" in p)
    implement = next(i for i, p in enumerate(prompts) if "Implementa il piano" in p
                     and "Correzioni" not in p)  # fmt: skip
    assert fix < implement
    run_id = dict(events)["run"]["run_id"]
    stored = (await client.get(f"/teams/{team['id']}/runs/{run_id}")).json()
    assert (
        stored["status"] == "done"
        and "La sintesi del coordinatore non è riuscita" in (stored["summary"])
    )


def test_split_by_file_chains_the_editor_one_file_at_a_time() -> None:
    from app.services.team.planning import split_by_file

    max_, vera = _agent("Max", True), _agent("Vera", False)
    plan = [_task(max_, "Cambia tutto"), _task(vera, "Rivedi", (0,))]
    out = split_by_file(plan, ["a.php", "b.php", "c.php"])
    assert [t.agent.name for t in out] == ["Max", "Max", "Max", "Vera"]
    assert [t.depends_on for t in out] == [(), (0,), (1,), (2,)]  # la revisione segue l'ultimo
    assert "SOLO sul file `b.php`" in out[1].instruction and "a.php, c.php" in out[1].instruction
    # Un solo file, troppi file o più agenti che modificano: il piano resta com'è.
    assert split_by_file(plan, ["a.php"]) is plan
    assert split_by_file(plan, [f"{n}.php" for n in range(5)]) is plan
    two_editors = [_task(max_, "x"), _task(_agent("Bruno", True), "y")]
    assert split_by_file(two_editors, ["a.php", "b.php"]) is two_editors


def test_review_without_verdict_line_is_detected() -> None:
    from app.services.team.review import review_verdict

    assert review_verdict("Devo aggiungere il nonce. Lo cerco nel contesto del form:") is None
    assert review_verdict("ok\nESITO: OK") == (True, "")


def test_the_coordinator_can_choose_a_resting_agent_and_sees_who_rests() -> None:
    from app.services.team.planning import parse_plan_json, roster
    from app.services.team.setup import default_team

    team = default_team("Progetto", None, ["Angular"])
    for index, section in enumerate(team.sections):
        section.id = uuid.UUID(int=index + 1)
    for agent in team.agents:
        agent.id = uuid.uuid4()
        agent.section_id = next(s.id for s in team.sections if agent in s.agents)
    text = json.dumps(
        {"notes": "x", "tasks": [{"agent": "Dario", "instruction": "Trova l'errore"}]}
    )
    # Senza il permesso di scegliere chi riposa, Dario non è valido.
    assert parse_plan_json(text, team)[1] == []
    notes, tasks = parse_plan_json(text, team, with_resting=True)
    assert [t.agent.name for t in tasks] == ["Dario"] and tasks[0].agent.seated is False
    assert "a riposo" in roster(team, with_resting=True)
    assert "Dario" not in roster(team)


def test_a_plan_with_only_analysis_gets_a_writer_unless_the_request_is_a_question() -> None:
    from app.services.team.planning import ensure_editor

    leo = SimpleNamespace(
        id=uuid.uuid4(), name="Leo", can_edit=False, profile="general", seated=True, section_id=1
    )
    max_ = SimpleNamespace(
        id=uuid.uuid4(), name="Max", can_edit=True, profile="coding", seated=True, section_id=2
    )
    team = SimpleNamespace(
        agents=[leo, max_],
        sections=[SimpleNamespace(id=1, name="R"), SimpleNamespace(id=2, name="C")],
    )
    planned = [_task(leo, "Analizza")]
    fixed = ensure_editor(planned, team, "Chi resta 7 giorni non ha lo sconto.", True)  # type: ignore[arg-type]
    assert [t.agent.name for t in fixed] == ["Leo", "Max"] and fixed[1].depends_on == (0,)
    # Una domanda, o nessun workspace: il piano resta com'è.
    assert ensure_editor(planned, team, "Come si calcola lo sconto?", True) == planned  # type: ignore[arg-type]
    assert ensure_editor(planned, team, "Analizza i prezzi", True) == planned  # type: ignore[arg-type]
    assert ensure_editor(planned, team, "Correggi lo sconto", False) == planned  # type: ignore[arg-type]
    # Già c'è chi scrive: nessuna aggiunta.
    both = [_task(leo, "Analizza"), _task(max_, "Scrivi", (0,))]
    assert ensure_editor(both, team, "Correggi lo sconto", True) == both  # type: ignore[arg-type]


def test_the_review_waits_for_whoever_writes() -> None:
    from app.services.team.planning import PlannedTask, review_last

    def agent(name: str, profile: str) -> SimpleNamespace:
        return SimpleNamespace(name=name, can_edit=False, profile=profile)

    code, check = SimpleNamespace(name="Codice"), SimpleNamespace(name="Revisione")
    vera, max_, leo = agent("Vera", "general"), agent("Max", "coding"), agent("Leo", "general")
    planned = [
        PlannedTask(vera, check, "Controlla la logica", ()),  # type: ignore[arg-type]
        PlannedTask(max_, code, "Aggiungi l'endpoint", ()),  # type: ignore[arg-type]
    ]
    fixed = review_last(planned)
    assert [t.agent.name for t in fixed] == ["Max", "Vera"] and fixed[1].depends_on == (0,)
    # L'analisi da cui parte chi scrive resta prima; il piano già giusto non cambia.
    good = [
        PlannedTask(leo, code, "Analizza", ()),  # type: ignore[arg-type]
        PlannedTask(vera, check, "Trova il punto", ()),  # type: ignore[arg-type]
        PlannedTask(max_, code, "Correggi", (0, 1)),  # type: ignore[arg-type]
    ]
    assert review_last(good) == good


def test_whoever_writes_is_always_reviewed() -> None:
    from app.services.team.planning import ensure_reviewer

    def agent(name: str, profile: str, can_edit: bool, section: int) -> SimpleNamespace:
        return SimpleNamespace(
            id=uuid.uuid4(), name=name, can_edit=can_edit, profile=profile, seated=True,
            section_id=section,
        )  # fmt: skip

    max_ = agent("Max", "coding", True, 1)
    vera = agent("Vera", "general", False, 2)
    team = SimpleNamespace(
        agents=[max_, vera],
        sections=[SimpleNamespace(id=1, name="Codice"), SimpleNamespace(id=2, name="Revisione")],
    )
    alone = [_task(max_, "Correggi")]
    fixed = ensure_reviewer(alone, team, "Correggi lo sconto", True)  # type: ignore[arg-type]
    assert [t.agent.name for t in fixed] == ["Max", "Vera"] and fixed[1].depends_on == (0,)
    assert "Correggi lo sconto" in fixed[1].instruction
    # Già rivisto, nessun workspace o solo analisi: il piano resta com'è.
    reviewed = [_task(max_, "Correggi"), _task(vera, "Rivedi", (0,))]
    assert ensure_reviewer(reviewed, team, "x", True) == reviewed  # type: ignore[arg-type]
    assert ensure_reviewer(alone, team, "x", False) == alone  # type: ignore[arg-type]
    assert ensure_reviewer([_task(vera, "Analizza")], team, "x", True) == [_task(vera, "Analizza")]  # type: ignore[arg-type]
    # Senza nessuno che faccia la revisione al tavolo, niente.
    solo = SimpleNamespace(agents=[max_], sections=team.sections)
    assert ensure_reviewer(alone, solo, "x", True) == alone  # type: ignore[arg-type]


def test_questions_that_ask_for_a_file_reach_whoever_writes() -> None:
    from app.services.team.planning import WRITES_FILE, ensure_editor

    leo = SimpleNamespace(
        id=uuid.uuid4(), name="Leo", can_edit=False, profile="general", seated=True, section_id=1
    )
    max_ = SimpleNamespace(
        id=uuid.uuid4(), name="Max", can_edit=True, profile="coding", seated=True, section_id=2
    )
    team = SimpleNamespace(
        agents=[leo, max_],
        sections=[SimpleNamespace(id=1, name="R"), SimpleNamespace(id=2, name="C")],
    )
    request = (
        "Leggi il codice e rispondi. Scrivi le risposte nel file NOTE.md, una per riga.\n"
        "1. Quanti utenti può avere un gruppo?"
    )
    fixed = ensure_editor([_task(leo, "Analizza")], team, request, True)  # type: ignore[arg-type]
    assert [t.agent.name for t in fixed] == ["Leo", "Max"] and "un file" in fixed[1].instruction
    for question in (
        "Cosa fa ordini.py?",
        "Come si crea un ordine? Guarda ordini.py",
        "Spiega perché crea fallisce in ordini.py",
        "Riassumi il progetto e scrivi le idee",
    ):
        assert not WRITES_FILE.search(question), question


def test_whoever_reviews_knows_which_requested_names_are_missing() -> None:
    from app.services.team.prompts import missing_names, missing_names_warning

    request = (
        "Aggiungi pagine/sconti.py con la funzione sconta(servizio, id_ordine, percentuale): "
        "soglia negativa ErroreDominio SOGLIA_NON_VALIDA (vedi anche listino.py)."
    )
    good = (
        "def sconta(servizio, id_ordine, percentuale):\n"
        "    raise ErroreDominio('SOGLIA_NON_VALIDA')\n"
    )
    assert missing_names(request, {"pagine/sconti.py": good}) == []
    bad = good.replace("percentuale", "percentile").replace("ErroreDominio", "ValueError")
    assert missing_names(request, {"pagine/sconti.py": bad}) == ["percentuale", "ErroreDominio"]
    assert "percentuale" in missing_names_warning(["percentuale"])
    # Prosa, parentesi con frasi e lavori senza modifiche non dicono niente.
    assert missing_names("Correggi il totale (è sbagliato, credo)", {"a.py": "x"}) == []
    assert missing_names(request, {}) == [] and missing_names_warning([]) == ""


def test_whoever_reviews_knows_which_project_classes_the_work_ignored(tmp_path: Path) -> None:
    from app.services.team.prompts import ignored_classes, ignored_classes_warning

    (tmp_path / "negozio").mkdir()
    (tmp_path / "negozio" / "listino.py").write_text("class Listino:\n    pass\n")
    request = "Aggiungi negozio/cari.py: cari(listino, soglia) restituisce i prodotti sopra soglia."
    as_dict = {"negozio/cari.py": "def cari(listino: dict, soglia):\n    return listino.items()\n"}
    found = ignored_classes(request, str(tmp_path), as_dict)
    assert found == ["Listino (negozio/listino.py)"]
    assert "Listino" in ignored_classes_warning(found) and ignored_classes_warning([]) == ""
    # Basta che la classe vera compaia, anche solo nei test.
    real = {**as_dict, "tests/test_cari.py": "from negozio.listino import Listino\n"}
    assert ignored_classes(request, str(tmp_path), real) == []
    assert ignored_classes("Correggi il listino", str(tmp_path), as_dict) == []
    assert ignored_classes(request, str(tmp_path), {}) == []


def test_whoever_reviews_knows_when_a_requested_function_is_only_a_method(tmp_path: Path) -> None:
    from app.services.team.names import buried_functions, buried_functions_warning

    root = str(tmp_path)
    request = "Aggiungi pagine/resi.py con la funzione rendi(servizio, id_ordine). Rispetta tutto."
    method = "class Resi:\n    def rendi(self, servizio, id_ordine):\n        return 1\n"
    path = "pagine/resi.py"
    found = buried_functions(request, root, {path: method})
    assert found == ["rendi (in pagine/resi.py è un metodo di Resi)"]
    assert "DA CORREGGERE" in buried_functions_warning(found) and buried_functions_warning([]) == ""
    # L'avviso arriva a chi rivede, non a chi scrive.
    from app.db.models import TeamTask
    from app.services.team import default_team
    from app.services.team.planning import PlannedTask, seated
    from app.services.team.prompts import task_prompt

    team = default_team("T", None)
    task = PlannedTask(seated(team)[0], team.sections[0], "Rivedi")
    done = [TeamTask(agent_name="Max", section_name="S", status="done", instruction="i", output="")]
    assert found[0] in task_prompt(request, task, done, review=True, buried=found)
    assert found[0] not in task_prompt(request, task, done, buried=found)
    # Importabile come chiesto: definita, assegnata, sotto un if, o importata in un altro file.
    for good in (
        "def rendi(servizio, id_ordine):\n    return 1\n",
        method + "\n\nrendi = Resi().rendi\n",
        method + "\n\nif True:\n    async def rendi(s, i):\n        return 1\n",
    ):
        assert buried_functions(request, root, {path: good}) == []
    # Un assegnamento dentro la classe o una variabile locale non la rendono importabile.
    assert buried_functions(request, root, {path: method + "    rendi = rendi\n"}) == found
    local = method + "\n\ndef altro():\n    rendi = 1\n    return rendi\n"
    assert buried_functions(request, root, {path: local}) == found
    # I test che se la costruiscono da soli non contano.
    helper = {
        path: method,
        "tests/test_resi.py": "from pagine.resi import Resi\n\nrendi = Resi().rendi\n",
    }
    assert buried_functions(request, root, helper) == found
    # Si chiede un metodo, il metodo c'era già, il file non si legge o non è Python.
    asked = "Aggiungi alla classe Resi rendi(servizio, id_ordine)."
    assert buried_functions(asked, root, {path: method}) == []
    assert buried_functions(request, root, {path: "class Resi(:\n"}) == []
    assert buried_functions(request, root, {"resi.ts": method}) == []
    assert buried_functions(request, root, {}) == []
    (tmp_path / "pagine").mkdir()
    (tmp_path / path).write_text(method)
    assert buried_functions("Correggi rendi(servizio, id_ordine)", root, {path: method}) == []


def test_names_copied_wrong_go_back_to_the_requested_ones() -> None:
    from app.services.team.names import miscopied, names_note, restore_names

    request = "Aggiungi voti.py: piu_votati(schede, quanti); errore QUANTI_NON_VALIDO, id_scheda."
    assert restore_names("piu_votate(schede) ordina; piu_votati", request) == (
        "piu_votati(schede) ordina; piu_votati"
    )
    assert miscopied("QUANTI_NON_VALIDI", request) == {"QUANTI_NON_VALIDI": "QUANTI_NON_VALIDO"}
    # Nomi diversi, non storpiati, e nomi che la richiesta usa in entrambe le forme.
    assert miscopied("test_piu_votati_vuoto conta_voti schede", request) == {}
    assert miscopied("piu_votate", request + " Lascia piu_votate com'è.") == {}
    # Il verdetto resta com'è: si aggiunge il nome giusto.
    note = names_note("rinominare piu_votati in piu_votate", request)
    assert "`piu_votati`, non `piu_votate`" in note and names_note("tutto bene", request) == ""


def test_files_guessed_by_the_coordinator_are_not_a_limit() -> None:
    from app.services.team.prompts import guessed_files_note

    request = "Se un ordine è rifiutato gli altri prodotti restano bloccati. Correggi."
    author = guessed_files_note(request, "Modifica solo src/scorte.py e il README.md.", False)
    assert "src/scorte.py" in author and "README" not in author and "altro file" in author
    assert "va bene" in guessed_files_note(request, "Rivedi scorte.py", True)
    # File chiesti dall'utente, o nessun file: niente da dire.
    assert guessed_files_note("Correggi scorte.py", "Modifica solo src/scorte.py", False) == ""
    assert guessed_files_note(request, "Correggi il difetto", False) == ""


def test_whoever_adds_tasks_sees_verdicts_and_decisions() -> None:
    from app.db.models import TeamTask
    from app.services.team import default_team
    from app.services.team.review import parse_extra_tasks, replan_messages

    team = default_team("T", None)
    done = TeamTask(agent_name="Vera", status="done", output="x" * 5000 + " ESITO: DA CORREGGERE")
    messages = replan_messages(team, "r", [done], decisions="- [decision] errore RESO_STATO")
    assert "RESO_STATO" in messages[0].content and "ESITO: DA CORREGGERE" in messages[1].content
    assert len(messages[1].content) < 2000
    assert "senza inventarle" in replan_messages(team, "r", [done])[0].content
    text = json.dumps({"tasks": [{"agent": "Max", "instruction": "scrivi piu_votate"}]})
    _, extra = parse_extra_tasks(text, team, 1, request="funzione piu_votati(schede)")
    assert extra[0].instruction == "scrivi piu_votati"


async def test_the_coordinator_plans_with_the_recorded_decisions(
    client: httpx.AsyncClient, provider: FakeProvider, tmp_path: Path, settings: Settings
) -> None:
    from app.memory.service import get_memory

    settings.workspace_roots = [str(tmp_path)]
    roots = [tmp_path / name for name in ("negozio", "altro")]
    for root in roots:
        root.mkdir()
        (root / "a.py").write_text("x = 1\n")
    ws, other = [
        (await client.post("/workspaces", json={"name": r.name, "root_path": str(r)})).json()
        for r in roots
    ]
    memory = get_memory()
    assert memory is not None
    question = "Aggiungi il calcolo dei resi dei clienti"
    for content, where in (("RESO_STATO", ws), ("SEGRETO_ALTRUI", other)):
        await memory.add_fact(
            f"{question}: errore {content}", kind="decision", source="user", review=False,
            workspace_id=uuid.UUID(where["id"]),
        )  # fmt: skip
    team = (await client.post("/teams", json={"name": "T", "workspace_id": ws["id"]})).json()
    provider.turns = [text_turn('{"tasks": [{"agent": "Leo", "instruction": "pensa"}]}'),
                      text_turn("Fatto."), text_turn("Sintesi.")]  # fmt: skip
    await client.post(f"/teams/{team['id']}/runs", json={"request": question})
    planning = provider.calls[0]["messages"][0].content
    assert "RESO_STATO" in planning and "SEGRETO_ALTRUI" not in planning


def test_an_english_request_gets_an_english_plan_answers_and_summary() -> None:
    team = default_team("T", None)
    agent = next(a for a in team.agents if a.name == "Max")
    task = PlannedTask(agent, team.sections[0], "Fix it", ())
    english = "The Budget test is failing. Find the cause and fix it in the code."
    italian = "Il test della cassa fallisce. Trova la causa e correggila nel codice."
    for request, expected in ((english, True), (italian, False)):
        texts = [
            planning_messages(team, request, None)[-1].content,
            task_prompt(request, task, [], act=True),
            summary_prompt(request, []),
            replan_messages(team, request, [])[-1].content,
        ]
        assert [("in English" in text) for text in texts] == [expected] * 4
    # L'invito a usare subito gli strumenti resta in fondo: è lì che funziona.
    assert task_prompt(english, task, [], act=True).endswith(ACT_RULE)


def test_the_outcome_lines_follow_the_language_of_the_request() -> None:
    state = {"verification": {"status": "verified", "label": "verificato: le prove passano"}}
    proposed = {"Max": ["a.py (da approvare)"]}
    assert outcome_header(state, proposed, [], english=True) == (
        "> **Review outcome: verified: the checks pass**\n"
        "> Proposed changes: 1 — a.py (to approve); approve them in the “Changes” panel.\n\n"
    )
    assert "Esito della revisione: verificato" in outcome_header(state, proposed, [])


def test_the_summary_of_an_english_request_reads_no_italian_labels() -> None:
    output = "Ok.\n## Consegna\n- Fatto: x\n- File: a.py\n- Verifiche: t → uscita 0\nESITO: OK"
    done = SimpleNamespace(agent_name="Max", section_name="Codice", output=output, status="done")
    files = {"Max": ["a.py (da approvare)"]}
    text = summary_prompt("Find the cause and fix it in the code.", [done], files)  # type: ignore[list-item]
    assert "### Max (Code)" in text and "Changes really proposed: a.py (to approve)" in text
    leaked = ("Consegna", "Fatto:", "Verifiche", "ESITO", "Modifiche", "uscita")
    assert not any(w in text for w in leaked)
    # Le note del coordinatore, in italiano, non cambiano la lingua della risposta.
    noted = "Fix the bug in it.\n\n(Esito della verifica: non è garantito. Dillo nella sintesi.)"
    assert "in English" in summary_prompt(noted, [done], files, user_text="Fix the bug in it.")  # type: ignore[list-item]
    italian = summary_prompt("Trova la causa e correggila nel codice.", [done], files)  # type: ignore[list-item]
    assert "Modifiche proposte davvero: a.py (da approvare)" in italian and "## Consegna" in italian
