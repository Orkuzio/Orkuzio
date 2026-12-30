import base64
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from app.agents.auto import AutoOptions, EscalationMonitor, build_ladder, cloud_needs_cap
from app.config import Settings
from app.llm.base import ModelInfo, TextDelta, Usage
from app.llm.openai_compat import OpenAICompatProvider
from app.runtime import model_health
from tests.conftest import FakeProvider, parse_sse, tool_turn

PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
)
MODELS = [
    ModelInfo("qwen3:8b", "ollama", ["completion", "tools", "thinking"]),
    ModelInfo("gemma3:12b", "ollama", ["completion", "vision"]),
    ModelInfo("llama3.2-vision:latest", "ollama", ["completion", "tools", "vision"]),
    ModelInfo("@or/claude", "or", ["completion", "tools", "vision"], remote=True),
]
LADDER = ["qwen3:8b", "qwen3:8b+think", "gemma3:12b", "llama3.2-vision:latest", "missing:1b",
          "@or/claude"]  # fmt: skip


def labels(*, needs_tools: bool, needs_vision: bool, allow_remote: bool) -> list[str]:
    return [
        r.label
        for r in build_ladder(
            LADDER,
            MODELS,
            needs_tools=needs_tools,
            needs_vision=needs_vision,
            allow_remote=allow_remote,
        )
    ]


def test_ladder_filters_by_needs_and_privacy() -> None:
    assert labels(needs_tools=False, needs_vision=False, allow_remote=True) == [
        "qwen3:8b", "qwen3:8b + ragionamento", "gemma3:12b", "llama3.2-vision:latest", "@or/claude",
    ]  # fmt: skip
    assert labels(needs_tools=True, needs_vision=True, allow_remote=True) == [
        "llama3.2-vision:latest", "@or/claude",
    ]  # fmt: skip
    assert labels(needs_tools=True, needs_vision=False, allow_remote=False) == [
        "qwen3:8b", "qwen3:8b + ragionamento", "llama3.2-vision:latest",
    ]  # fmt: skip
    first = build_ladder(LADDER, MODELS, needs_tools=False, needs_vision=False, allow_remote=True)[
        0
    ]
    assert first.think is False  # qwen3 senza "+think": ragionamento spento


def test_monitor_detects_errors_and_loops() -> None:
    monitor = EscalationMonitor()
    assert monitor.on_tool_result("read_file", {"path": "a"}, False) is None
    assert monitor.on_tool_result("read_file", {"path": "b"}, False) is None
    assert "3 errori" in (monitor.on_tool_result("search", {"q": 1}, False) or "")
    monitor.reset()
    for _ in range(2):
        assert monitor.on_tool_result("list_dir", {"path": "."}, True) is None
    assert "stessa chiamata" in (monitor.on_tool_result("list_dir", {"path": "."}, True) or "")


async def _chat(client: httpx.AsyncClient, **payload: object) -> list[tuple[str, dict]]:
    response = await client.post("/chat", json=payload)
    assert response.status_code == 200, response.text
    return parse_sse(response.text)


async def test_auto_picks_vision_model_for_images(
    client: httpx.AsyncClient, provider: FakeProvider
) -> None:
    upload = await client.post("/attachments", files={"file": ("shot.png", PNG, "image/png")})
    events = await _chat(
        client, model="auto", content="cosa vedi?", attachment_ids=[upload.json()["id"]]
    )
    assert events[0][1]["model"] == "@ollama/gemma3:12b" and events[0][1]["auto"] is True
    assert provider.calls[-1]["model"] == "gemma3:12b"
    assert events[-1][0] == "done" and events[-1][1]["model"] == "@ollama/gemma3:12b"


async def test_auto_plain_chat_uses_first_rung_without_thinking(
    client: httpx.AsyncClient, provider: FakeProvider
) -> None:
    events = await _chat(client, model="auto", content="ciao")
    assert events[0][1]["model"] == "@ollama/qwen3:8b" and events[0][1]["think"] is False
    assert provider.calls[-1]["think"] is False


async def test_auto_escalates_locally_on_provider_error(
    client: httpx.AsyncClient, provider: FakeProvider
) -> None:
    provider.fail_models = {"qwen3:8b": "Ollama 400: invalid prompt"}
    events = await _chat(client, model="auto", content="ciao")
    escalations = [d for n, d in events if n == "escalate"]
    # qwen3:8b fallisce sia senza che con ragionamento: si arriva a gemma3.
    assert [e["to_label"] for e in escalations] == [
        "@ollama/qwen3:8b + ragionamento",
        "@ollama/gemma3:12b",
    ]
    assert "invalid prompt" in escalations[0]["reason"]
    assert events[-1][0] == "done" and events[-1][1]["model"] == "@ollama/gemma3:12b"
    assert [c["model"] for c in provider.calls] == ["qwen3:8b", "qwen3:8b", "gemma3:12b"]
    assert [c["think"] for c in provider.calls] == [False, True, None]


async def test_auto_skips_a_local_model_that_failed_to_load(
    client: httpx.AsyncClient, provider: FakeProvider, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = 1000
    monkeypatch.setattr(model_health, "time", SimpleNamespace(time=lambda: now))
    provider.fail_models = {"qwen3:8b": "Ollama 500: unable to load model: /private/blobs/abc"}
    await _chat(client, model="auto", content="ciao")
    # Il gradino con ragionamento caricherebbe lo stesso modello.
    assert [c["model"] for c in provider.calls] == ["qwen3:8b", "gemma3:12b"]

    provider.calls.clear()
    provider.fail_models.clear()
    now += 119
    events = await _chat(client, model="auto", content="ciao")
    assert [c["model"] for c in provider.calls] == ["gemma3:12b"]
    assert any(n == "escalate" and "unable to load model" in d["reason"] for n, d in events)
    hints = (await client.get("/models/ladder-health")).json()["hints"]
    assert any("qwen3:8b è saltato" in h and "unable to load model" in h for h in hints)
    assert "/private/" not in str(hints)
    # Saltare il modello non deve aggiungere altri insuccessi alle statistiche dei 30 giorni.
    stats = (await client.get("/settings/auto")).json()["stats"]
    assert stats["@ollama/qwen3:8b"] == {"starts": 1, "successes": 0}
    assert stats["@ollama/gemma3:12b"] == {"starts": 1, "successes": 1}

    now += 1
    await _chat(client, model="auto", content="ciao")
    assert provider.calls[-1]["model"] == "qwen3:8b"
    hints = (await client.get("/models/ladder-health")).json()["hints"]
    assert not any("unable to load model" in h for h in hints)


async def test_local_load_failure_still_allows_manual_retries_and_asks_before_cloud(
    client: httpx.AsyncClient, provider: FakeProvider
) -> None:
    await client.put("/settings/auto", json={"ladder": ["qwen3:8b", "kimi:cloud"]})
    provider.fail_models = {"qwen3:8b": "out of memory"}
    await _chat(client, model="auto", content="ciao")
    provider.fail_models.clear()
    events = await _chat(client, model="auto", content="ciao")
    assert events[-1][0] == "escalation_request" and "out of memory" in events[-1][1]["reason"]
    assert [c["model"] for c in provider.calls] == ["qwen3:8b"]

    manual = await _chat(client, model="qwen3:8b", content="ciao")
    assert manual[-1][0] == "done" and manual[-1][1]["model"] == "@ollama/qwen3:8b"


@pytest.fixture
def project(tmp_path: Path, settings: Settings) -> Path:
    root = tmp_path / "energy"
    (root / "src").mkdir(parents=True)
    (root / "src" / "budget.ts").write_text("export const total = 1;\n")
    settings.workspace_roots = [str(tmp_path)]
    return root


async def test_tool_errors_escalate_then_ask_before_cloud(
    client: httpx.AsyncClient,
    provider: FakeProvider,
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def cloud_stream(self, model, messages, **kwargs):  # noqa: ANN001, ANN003, ANN202
        # Il cloud riprende vedendo tutto quello che è successo prima.
        assert any(m.role == "tool" for m in messages)
        yield TextDelta("Risolto dal cloud")
        yield Usage(1, 1, 1)

    monkeypatch.setattr(OpenAICompatProvider, "chat_stream", cloud_stream)
    await client.post("/providers", json={
        "name": "OR", "slug": "or", "base_url": "https://openrouter.ai/api/v1",
        "models": [{"id": "claude", "capabilities": ["completion", "tools", "vision"]}],
    })  # fmt: skip
    await client.put(
        "/settings/auto", json={"ladder": ["qwen3:8b", "llama3.2-vision:latest", "@or/claude"]}
    )
    ws = await client.post("/workspaces", json={"name": "E", "root_path": str(project),
                                                "privacy_policy": "cloud_allowed"})  # fmt: skip
    bad = tool_turn("read_file", path="../fuori.txt")
    provider.turns = [bad, bad, bad, bad, bad, bad]

    events = await _chat(client, model="auto", workspace_id=ws.json()["id"], content="leggi")
    names = [n for n, _ in events]
    assert "escalate" in names and names[-1] == "escalation_request"
    request = events[-1][1]
    assert request["to"] == "@or/claude" and "errori di strumento" in request["reason"]
    conv_id = events[0][1]["conversation_id"]

    resumed = await _chat(client, conversation_id=conv_id, resume=True, model="@or/claude")
    assert resumed[0][1]["model"] == "@or/claude"
    assert resumed[-1][0] == "done" and "Risolto dal cloud" in str(resumed)
    conv = (await client.get(f"/conversations/{conv_id}")).json()
    assert conv["model"] == "auto"  # la ripresa non cambia la modalità della conversazione
    assert [m["role"] for m in conv["messages"]].count("user") == 1


async def test_local_only_workspace_never_proposes_cloud(
    client: httpx.AsyncClient, provider: FakeProvider, project: Path
) -> None:
    await client.post("/providers", json={
        "name": "OR", "slug": "or", "base_url": "https://openrouter.ai/api/v1",
        "models": [{"id": "claude", "capabilities": ["completion", "tools"]}],
    })  # fmt: skip
    await client.put("/settings/auto", json={"ladder": ["qwen3:8b", "@or/claude"]})
    ws = await client.post("/workspaces", json={"name": "E", "root_path": str(project)})
    provider.fail_models = {"qwen3:8b": "boom"}
    events = await _chat(client, model="auto", workspace_id=ws.json()["id"], content="x")
    assert events[-1][0] == "error" and "non ci sono modelli più capaci" in events[-1][1]["message"]
    assert "escalation_request" not in [n for n, _ in events]


async def test_resume_with_remote_model_respects_privacy(
    client: httpx.AsyncClient, project: Path
) -> None:
    await client.post("/providers", json={
        "name": "OR", "slug": "or", "base_url": "https://openrouter.ai/api/v1",
        "models": [{"id": "claude", "capabilities": ["completion", "tools"]}],
    })  # fmt: skip
    ws = await client.post("/workspaces", json={"name": "E", "root_path": str(project)})
    conv_id = (await _chat(client, workspace_id=ws.json()["id"], content="x"))[0][1][
        "conversation_id"
    ]
    response = await client.post(
        "/chat", json={"conversation_id": conv_id, "resume": True, "model": "@or/claude"}
    )
    assert response.status_code == 422 and "solo locale" in response.json()["detail"]


async def test_auto_settings_endpoint(client: httpx.AsyncClient) -> None:
    initial = (await client.get("/settings/auto")).json()
    assert initial["ladder"] == initial["default_ladder"]
    assert initial["ladder"][0] == "@ollama/qwen3:8b"
    saved = await client.put("/settings/auto", json={"ladder": [" gemma3:12b ", "", "qwen3:8b"]})
    assert saved.json()["ladder"] == ["gemma3:12b", "qwen3:8b"]
    twice = ["qwen3:8b", "gemma3:12b", "qwen3:8b", "qwen3:8b+think"]
    deduped = await client.put("/settings/auto", json={"ladder": twice})
    assert deduped.json()["ladder"] == ["qwen3:8b", "gemma3:12b", "qwen3:8b+think"]
    assert (await client.put("/settings/auto", json={"ladder": []})).status_code == 422


async def test_first_rung_remote_still_asks(
    client: httpx.AsyncClient, provider: FakeProvider
) -> None:
    await client.post("/providers", json={
        "name": "OR", "slug": "or", "base_url": "https://openrouter.ai/api/v1",
        "models": [{"id": "claude", "capabilities": ["completion", "tools", "vision"]}],
    })  # fmt: skip
    # Nessun modello locale con vision nella scala: l'immagine porterebbe subito al cloud.
    await client.put("/settings/auto", json={"ladder": ["qwen3:8b", "@or/claude"]})
    upload = await client.post("/attachments", files={"file": ("a.png", PNG, "image/png")})
    events = await _chat(client, model="auto", content="?", attachment_ids=[upload.json()["id"]])
    assert [n for n, _ in events] == ["meta", "escalation_request"]
    assert events[1][1]["to"] == "@or/claude" and "nessun modello locale" in events[1][1]["reason"]
    assert provider.calls == []  # niente è stato inviato a nessun modello


HTML_LOOP = (
    '<div class="checkbox-wrapper-21">\n  <label class="control control--checkbox">\n'
    '  Parcheggio Coperto\n  <input readonly id="cbIndoor" type="checkbox" />\n'
    '  <div class="control__indicator"></div>\n  </label>\n</div>\n'
)


def test_repeating_spots_a_loop_but_not_normal_code() -> None:
    """Visto dal vivo: mistral-small:24b ha ripetuto questo HTML per 61.000 caratteri."""
    from app.runtime.runaway import repeating

    assert repeating("Ecco la modifica:\n" + HTML_LOOP * 40)
    source = (Path(__file__).parents[1] / "app" / "services" / "chat" / "stream.py").read_text()
    assert repeating(source) is None  # codice vero, lungo, con righe simili: non è un ciclo
    assert repeating("breve") is None


async def test_auto_stops_an_answer_that_loops_and_climbs(
    client: httpx.AsyncClient, provider: FakeProvider
) -> None:
    from app.llm.base import TextDelta, Usage

    chunks = [TextDelta(HTML_LOOP) for _ in range(60)]
    provider.turns = [
        [*chunks, Usage(10, 5000, 100)],
        [TextDelta("Risposta giusta."), Usage(1, 1, 1)],
    ]
    events = await _chat(client, model="auto", content="ciao")
    [escalation] = [d for n, d in events if n == "escalate"][:1]
    assert "ripete" in escalation["reason"]
    assert "retract" in [n for n, _ in events]
    assert events[-1][0] == "done"
    # Fermato mentre scriveva: dal primo modello non sono arrivati tutti i 60 blocchi.
    tokens = [d["text"] for n, d in events if n == "token"]
    assert tokens.count(HTML_LOOP) < 60


def test_the_monitor_counts_edit_errors_and_search_streaks() -> None:
    """Visto dal vivo: 5 propose_edit fallite con letture riuscite in mezzo, e ricerche a vuoto,
    senza che Auto salisse di modello."""
    from app.agents.auto import EscalationMonitor

    monitor = EscalationMonitor()
    for n in range(2):
        assert monitor.on_tool_result("propose_edit", {"n": n}, False) is None
        assert monitor.on_tool_result("read_file", {"n": n}, True) is None
    assert monitor.on_tool_result("propose_edit", {"n": 9}, False) == "3 modifiche non riuscite"

    monitor = EscalationMonitor()
    reasons = [monitor.on_tool_result("search", {"query": f"q{n}"}, True) for n in range(6)]
    assert reasons[:5] == [None] * 5 and "6 ricerche di fila" in str(reasons[5])
    monitor.reset()
    assert monitor.on_tool_result("search", {"query": "x"}, True) is None


async def test_unlimited_cloud_needs_no_question_and_no_daily_budget(
    client: httpx.AsyncClient, provider: FakeProvider
) -> None:
    """Budget cloud «senza limite»: Auto sale al cloud senza chiedere (0 = chiede sempre)."""
    saved = (await client.put("/settings/auto", json={
        "ladder": ["qwen3:8b", "kimi:cloud"], "cloud_unlimited": True, "monthly_limit_usd": 50,
    })).json()  # fmt: skip
    assert saved["cloud_unlimited"] is True and saved["cloud_budget_tokens"] == 0
    provider.fail_models = {"qwen3:8b": "out of memory"}
    events = await _chat(client, model="auto", content="ciao")
    names = [n for n, _ in events]
    assert "escalation_request" not in names and events[-1][0] == "done"
    assert events[-1][1]["model"] == "@ollama/kimi:cloud"
    limits = (await client.get("/limits")).json()
    assert limits["global"]["daily_cloud_tokens"]["unlimited"] is True


async def test_auto_stops_a_reasoning_that_loops(
    client: httpx.AsyncClient, provider: FakeProvider
) -> None:
    """Visto nel benchmark: qwen3:8b+think, 12.288 token di ragionamento ripetuto in 200 s."""
    from app.llm.base import TextDelta, ThinkingDelta, Usage

    loop = [ThinkingDelta("Devo controllare il ciclo for. Rileggo la funzione sumDays.\n")] * 300
    provider.turns = [[*loop, Usage(10, 5000, 100)], [TextDelta("Fatto."), Usage(1, 1, 1)]]
    events = await _chat(client, model="auto", content="ciao")
    [escalation] = [d for n, d in events if n == "escalate"][:1]
    assert "il ragionamento ripete" in escalation["reason"]
    assert events[-1][0] == "done"
    assert [n for n, _ in events].count("thinking") < 300  # fermato mentre ragionava


def test_a_model_that_does_not_chat_never_enters_the_ladder() -> None:
    """Visto dal vivo: un modello «decision» nella scala, «does not support chat» al piano."""
    from app.agents.auto import build_ladder
    from app.llm.base import ModelInfo

    models = [ModelInfo("tev1:4b", "o", ["decision"]), ModelInfo("qwen3:8b", "o", ["completion"])]
    ladder = build_ladder(["tev1:4b", "qwen3:8b"], models, needs_tools=False, needs_vision=False,
                          allow_remote=True)  # fmt: skip
    assert [r.model for r in ladder] == ["qwen3:8b"]


def test_a_long_history_is_shortened_but_keeps_the_request() -> None:
    """Visto dal vivo: oltre il contesto Ollama taglia i messaggi più vecchi, la richiesta
    sparisce e il modello risponde «no user query found in messages»."""
    from app.agents.routing import KEEP_RECENT, compact_for_context, estimate_tokens
    from app.llm.base import ChatMessage, ToolCall

    history = [ChatMessage("user", "Sposta il calcolo del prezzo sul server")]
    for i in range(12):
        call = ToolCall(f"c{i}", "read_file", {"path": f"f{i}.php"})
        result = ChatMessage("tool", "x" * 9_000, tool_name="read_file", tool_call_id=f"c{i}")
        history += [ChatMessage("assistant", "", tool_calls=(call,)), result]
    before = estimate_tokens(history, None, None)
    out, omitted = compact_for_context(history, 20_000, None, None)
    assert omitted > 0 and estimate_tokens(out, None, None) + 2_048 <= 20_000 < before + 2_048
    assert out[0] == history[0]  # la richiesta resta
    assert out[-KEEP_RECENT:] == history[-KEEP_RECENT:]  # gli ultimi passi restano interi
    assert out[2].content.startswith("[risultato di read_file omesso")
    assert compact_for_context(history, 1_000_000, None, None) == (history, 0)


def test_when_old_results_are_not_enough_recent_ones_are_trimmed_too() -> None:
    from app.agents.routing import compact_for_context, estimate_tokens
    from app.llm.base import ChatMessage, ToolCall

    history = [ChatMessage("user", "Sposta il calcolo")]
    for i in range(4):  # tutti tra gli ultimi 8 messaggi
        call = ToolCall(f"c{i}", "read_file", {"path": f"f{i}.php"})
        result = ChatMessage("tool", "y" * 30_000, tool_name="read_file", tool_call_id=f"c{i}")
        history += [ChatMessage("assistant", "", tool_calls=(call,)), result]
    out, omitted = compact_for_context(history, 12_000, None, None)
    assert omitted and estimate_tokens(out, None, None) + 2_048 <= 12_000
    assert out[0] == history[0]
    assert out[-1].content.startswith("y" * 1_000)  # l'ultimo tiene l'inizio


def test_withdrawing_to_rewrite_is_not_a_loop() -> None:
    monitor = EscalationMonitor()
    for n in range(6):
        assert monitor.on_tool_result("create_file", {"path": "a", "content": n}, True) is None
        assert monitor.on_tool_result("withdraw_edit", {"path": "a"}, True) is None
    # Riscrivere sempre la stessa cosa invece lo è, e anche ritirare senza riscrivere.
    monitor.reset()
    same = [monitor.on_tool_result("create_file", {"path": "a"}, True) for _ in range(3)]
    assert "stessa chiamata" in (same[-1] or "")
    monitor.reset()
    only = [monitor.on_tool_result("withdraw_edit", {"path": "a"}, True) for _ in range(3)]
    assert "stessa chiamata" in (only[-1] or "")


async def test_automatic_cloud_needs_a_monthly_cap(client: httpx.AsyncClient) -> None:
    """Il cloud senza conferma si accende solo con un tetto di spesa del mese."""
    ladder = {"ladder": ["qwen3:8b"]}
    start = (await client.get("/settings/auto")).json()
    assert start["cloud_budget_tokens"] == 0 and start["cloud_unlimited"] is False
    assert start["judge_goal"] is True and start["verify_answers"] is False
    for cloud in ({"cloud_budget_tokens": 1000}, {"cloud_unlimited": True}):
        refused = await client.put("/settings/auto", json={**ladder, **cloud})
        assert refused.status_code == 422 and "tetto di spesa" in refused.json()["detail"]
        assert (await client.get("/settings/auto")).json() == start  # niente salvato a metà
    capped = {**ladder, "cloud_budget_tokens": 1000, "monthly_limit_usd": 5}
    assert (await client.put("/settings/auto", json=capped)).status_code == 200
    # Togliere il tetto lasciando il cloud automatico: no. Tornare a chiedere: sì.
    without = {**capped, "monthly_limit_usd": 0}
    assert (await client.put("/settings/auto", json=without)).status_code == 422
    assert (await client.put("/settings/auto", json=ladder)).status_code == 200


def test_who_already_used_the_cloud_without_a_cap_can_save_the_rest() -> None:
    saved = AutoOptions(cloud_budget_tokens=1000)
    assert not cloud_needs_cap(AutoOptions(1000, verify_answers=True), saved)
    assert not cloud_needs_cap(AutoOptions(500), saved)
    assert cloud_needs_cap(AutoOptions(2000), saved)
    unlimited = AutoOptions(cloud_unlimited=True)
    assert cloud_needs_cap(unlimited, saved)
    assert not cloud_needs_cap(AutoOptions(cloud_unlimited=True, judge_goal=False), unlimited)
