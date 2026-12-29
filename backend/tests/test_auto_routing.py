import httpx
import pytest

from app.agents.auto import Rung
from app.agents.routing import (
    AutoTurn,
    answer_problem,
    clean_handoff,
    estimate_tokens,
    fits,
    num_ctx_for,
    parse_verdict,
    route_score,
    rung_stats,
    start_index,
    sticky_index,
)
from app.llm.base import ChatMessage, TextDelta, ToolCall, Usage
from app.llm.openai_compat import OpenAICompatProvider
from tests.conftest import FakeProvider, parse_sse

LADDER = [
    Rung("@o/small", False, False, context=8_192),
    Rung("@o/small", True, False, context=8_192),
    Rung("@o/big", None, False, context=32_768),
    Rung("@or/cloud", None, True),
]
KEYS = ["@o/small", "@o/small+think", "@o/big", "@or/cloud"]


def test_route_score() -> None:
    assert route_score("ciao, come stai?") == 0
    assert route_score("Progetta l'architettura del modulo") == 1
    assert route_score("perché fallisce?\n```\nTraceback (most recent call last)\n```") == 2
    assert route_score("x " * 1000 + "analizza") == 2


def test_sticky_index_with_decay() -> None:
    assert sticky_index([], KEYS) == 0
    escalated = AutoTurn("@o/small", "@o/big")
    assert sticky_index([escalated], KEYS) == 2
    calm = AutoTurn("@o/big", "@o/big")
    assert sticky_index([calm, calm, escalated], KEYS) == 2
    # Tre turni di fila senza bisogno di salire: si prova un gradino più leggero.
    assert sticky_index([calm, calm, calm, escalated], KEYS) == 1
    assert sticky_index([AutoTurn("x", "sconosciuto")], KEYS) == 0


def test_start_index_never_starts_on_cloud_and_skips_unreliable() -> None:
    assert start_index(LADDER, score=0, sticky=0, stats={}) == 0
    assert start_index(LADDER, score=5, sticky=0, stats={}) == 2  # ultimo locale
    assert start_index(LADDER, score=0, sticky=3, stats={}) == 2
    failing = rung_stats([AutoTurn("@o/small", "@o/big")] * 6)
    assert failing["@o/small"].rate == 0
    assert start_index(LADDER, score=0, sticky=0, stats=failing) == 1
    few = rung_stats([AutoTurn("@o/small", "@o/big")] * 2)  # troppo pochi per giudicare
    assert start_index(LADDER, score=0, sticky=0, stats=few) == 0


def test_context_budget() -> None:
    history = [ChatMessage("user", "x" * 30_000)]
    estimate = estimate_tokens(history, "sistema", None)
    assert 9_000 < estimate < 11_000
    assert not fits(LADDER[0], estimate) and fits(LADDER[2], estimate) and fits(LADDER[3], estimate)
    assert num_ctx_for(LADDER[2], estimate, 0) == 16_384  # scaglione
    assert num_ctx_for(LADDER[2], 100, 16_384) == 16_384  # minimo per gli strumenti
    assert num_ctx_for(LADDER[0], estimate, 0) == 8_192  # mai oltre il modello


def test_answer_problem() -> None:
    long_question = "Spiegami nel dettaglio " + "come funziona " * 30
    assert answer_problem("Mi dispiace, non posso aiutarti.", "x", used_tools=False,
                          in_workspace=False)  # fmt: skip
    # Una risposta breve non è più un errore di per sé.
    assert answer_problem("Sì.", long_question, used_tools=False, in_workspace=False) is None
    assert answer_problem("", "x", used_tools=False, in_workspace=False) == "risposta vuota"
    loop = "\n".join(["Il totale si calcola sommando i prezzi."] * 4)
    assert answer_problem(loop, "x", used_tools=False, in_workspace=False)
    leak = '{"name": "read_file", "arguments": {"path": "a.ts"}}'
    assert "chiamata di strumento" in answer_problem(
        leak, "x", used_tools=False, in_workspace=False
    )  # type: ignore[operator]
    assert answer_problem(
        "Ecco: [inserire qui il valore]", "x", used_tools=False, in_workspace=False
    )
    asks_code = "Scrivi una funzione Python che somma due numeri"
    assert answer_problem("Basta usare il più.", asks_code, used_tools=False, in_workspace=False)
    assert answer_problem("```python\ndef s(a, b):\n    return a + b\n```", asks_code,
                          used_tools=False, in_workspace=False) is None  # fmt: skip
    assert answer_problem("La funzione è giusta.", "c'è un bug nella funzione total?",
                          used_tools=False, in_workspace=True)  # fmt: skip
    assert answer_problem("La funzione è giusta.", "c'è un bug nella funzione total?",
                          used_tools=True, in_workspace=True) is None  # fmt: skip
    assert answer_problem("Ciao! Tutto bene.", "ciao", used_tools=False, in_workspace=False) is None


def test_parse_verdict() -> None:
    assert parse_verdict("YES") is None
    assert parse_verdict("NO: manca il secondo punto") == "manca il secondo punto"
    assert parse_verdict("") is None


def test_clean_handoff_keeps_facts_not_failed_text() -> None:
    call = ToolCall("c1", "read_file", {"path": "a"})
    messages = [
        ChatMessage("user", "domanda"),
        ChatMessage("assistant", "penso che... (sbagliato)", tool_calls=(call,)),
        ChatMessage("tool", "contenuto di a", tool_name="read_file", tool_call_id="c1"),
        ChatMessage("assistant", "risposta sbagliata"),
    ]
    kept = clean_handoff(messages, 1, "small", "rifiuto")
    assert [m.role for m in kept] == ["user", "assistant", "tool", "system"]
    assert kept[1].content == "" and kept[1].tool_calls == (call,)
    assert "small" in kept[-1].content


def test_clean_handoff_drops_failed_edits() -> None:
    read = ToolCall("c1", "read_file", {"path": "a"})
    bad = ToolCall("c2", "propose_edit", {"path": "README.md"})
    messages = [
        ChatMessage("user", "domanda"),
        ChatMessage("assistant", "", tool_calls=(read, bad)),
        ChatMessage("tool", "contenuto di a", tool_name="read_file", tool_call_id="c1"),
        ChatMessage("tool", "ERRORE: Non è un file", tool_name="propose_edit", tool_call_id="c2"),
        ChatMessage("assistant", "", tool_calls=(ToolCall("c3", "propose_edit", {}),)),
        ChatMessage("tool", "ERRORE: Non è un file", tool_name="propose_edit", tool_call_id="c3"),
    ]
    kept = clean_handoff(messages, 1, "small", "3 errori")
    assert [m.role for m in kept] == ["user", "assistant", "tool", "system"]
    assert kept[1].tool_calls == (read,)
    assert "failed edit attempts were removed" in kept[-1].content


# --- nella chat ----------------------------------------------------------------------------


async def _chat(client: httpx.AsyncClient, **payload: object) -> list[tuple[str, dict]]:
    response = await client.post("/chat", json={"model": "auto", **payload})
    assert response.status_code == 200, response.text
    return parse_sse(response.text)


async def test_bad_answer_is_retracted_and_escalated(
    client: httpx.AsyncClient, provider: FakeProvider
) -> None:
    provider.turns = [[TextDelta("Mi dispiace, non posso."), Usage(5, 3, 10)]]
    events = await _chat(client, content="spiegami la fotosintesi")
    names = [n for n, _ in events]
    assert names.index("retract") < names.index("escalate")
    assert "rifiuto" in next(d for n, d in events if n == "escalate")["reason"]
    assert events[-1][0] == "done"
    # Il modello successivo non vede la risposta scartata.
    assert not any("Mi dispiace" in m.content for m in provider.calls[-1]["messages"])
    conv = (await client.get(f"/conversations/{events[0][1]['conversation_id']}")).json()
    assistants = [m for m in conv["messages"] if m["role"] == "assistant"]
    assert [m["content"] for m in assistants] == ["Ciao Emanuele"]


async def test_conversation_remembers_the_rung_that_worked(
    client: httpx.AsyncClient, provider: FakeProvider
) -> None:
    provider.fail_models = {"qwen3:8b": "boom"}
    first = await _chat(client, content="ciao")
    assert first[-1][1]["model"] == "@ollama/gemma3:12b"
    provider.fail_models = {}
    second = await _chat(client, conversation_id=first[0][1]["conversation_id"], content="e poi?")
    # Riparte da dove ha funzionato, senza riprovare i gradini più leggeri.
    assert second[0][1]["model"] == "@ollama/gemma3:12b"
    assert "escalate" not in [n for n, _ in second]
    stats = (await client.get("/settings/auto")).json()["stats"]
    assert stats["@ollama/qwen3:8b"] == {"starts": 1, "successes": 0}
    assert stats["@ollama/gemma3:12b"] == {"starts": 1, "successes": 1}


async def test_difficult_request_starts_higher(
    client: httpx.AsyncClient, provider: FakeProvider
) -> None:
    events = await _chat(client, content="Analizza perché questo fallisce:\n```\nTraceback\n```")
    assert events[0][1]["model"] == "@ollama/gemma3:12b"  # due segnali → terzo gradino


async def test_cloud_budget_escalates_without_asking(
    client: httpx.AsyncClient, provider: FakeProvider, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def cloud_stream(self, model, messages, **kwargs):  # noqa: ANN001, ANN003, ANN202
        yield TextDelta("dal cloud")
        yield Usage(100, 50, 1)

    monkeypatch.setattr(OpenAICompatProvider, "chat_stream", cloud_stream)
    await client.post("/providers", json={
        "name": "OR", "slug": "or", "base_url": "https://openrouter.ai/api/v1",
        "models": [{"id": "claude", "capabilities": ["completion", "tools"]}],
    })  # fmt: skip
    ladder = {"ladder": ["qwen3:8b", "@or/claude"]}
    await client.put(
        "/settings/auto", json={**ladder, "cloud_budget_tokens": 50_000, "monthly_limit_usd": 50}
    )
    provider.fail_models = {"qwen3:8b": "boom"}
    events = await _chat(client, content="ciao")
    assert "escalation_request" not in [n for n, _ in events]
    assert events[-1][0] == "done" and events[-1][1]["model"] == "@or/claude"
    assert (await client.get("/settings/auto")).json()["cloud_used_today"] == 150

    # Budget esaurito: torna a chiedere.
    await client.put(
        "/settings/auto", json={**ladder, "cloud_budget_tokens": 200, "monthly_limit_usd": 50}
    )
    events = await _chat(client, content="ciao di nuovo")
    assert events[-1][0] == "escalation_request"


async def test_verifier_rejects_answer(client: httpx.AsyncClient, provider: FakeProvider) -> None:
    await client.put("/settings/auto", json={"ladder": ["qwen3:8b", "gemma3:12b"],
                                             "verify_answers": True})  # fmt: skip
    provider.turns = [
        [TextDelta("Parigi è in Germania."), Usage(5, 5, 5)],
        [TextDelta("NO: Parigi è in Francia")],  # il verificatore (gemma3)
        [TextDelta("Parigi è in Francia."), Usage(5, 5, 5)],
    ]
    events = await _chat(client, content="dove si trova Parigi?")
    escalate = next(d for n, d in events if n == "escalate")
    assert "verificatore" in escalate["reason"] and "Francia" in escalate["reason"]
    assert events[-1][1]["model"] == "@ollama/gemma3:12b"


async def test_num_ctx_follows_the_conversation(
    client: httpx.AsyncClient, provider: FakeProvider
) -> None:
    await _chat(client, content="ciao")
    assert provider.calls[-1]["num_ctx"] == 8_192
    await _chat(client, content="x" * 40_000)
    assert provider.calls[-1]["num_ctx"] == 16_384


async def test_context_grows_past_the_gpu_when_the_chat_cannot_be_shortened(
    client: httpx.AsyncClient, provider: FakeProvider, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def limit(self: object, ref: str) -> int:
        return 8_192

    monkeypatch.setattr("app.llm.registry.ModelRegistry.context_limit", limit)
    events = await _chat(client, content="ciao")
    assert provider.calls[-1]["num_ctx"] == 8_192
    assert not [d for n, d in events if n == "notice"]

    # Nessun risultato di strumenti da accorciare: a 8192 la risposta verrebbe troncata.
    events = await _chat(client, content="x" * 40_000)
    assert provider.calls[-1]["num_ctx"] == 16_384
    assert any("passa a 16384" in d["text"] for n, d in events if n == "notice")


class _FailsOnce(dict):
    """Fa fallire il modello solo la prima volta che viene chiamato."""

    def __init__(self, model: str, message: str) -> None:
        super().__init__()
        self.model, self.message, self.used = model, message, False

    def __contains__(self, key: object) -> bool:
        if key == self.model and not self.used:
            self.used = True
            return True
        return False

    def __getitem__(self, key: str) -> str:
        return self.message


async def test_token_repeat_limit_retries_same_model_before_escalating(
    client: httpx.AsyncClient, provider: FakeProvider
) -> None:
    provider.fail_models = _FailsOnce(
        "qwen3:8b", "Ollama 500: prediction aborted, token repeat limit reached"
    )
    events = await _chat(client, content="ciao")
    names = [n for n, _ in events]
    assert "escalate" not in names  # lo stesso modello ha riprovato e ce l'ha fatta
    assert events[-1][1]["model"] == "@ollama/qwen3:8b"
    assert "ripetuta" in provider.calls[-1]["messages"][-1].content  # il richiamo è nella chat


TOO_LONG = "Risposta interrotta dopo 12288 token: superato il tetto per risposta (12288)"


def test_at_the_table_the_code_lives_in_the_proposals() -> None:
    request, answer = "Rivedi: scrivi la funzione sconto", "Il lavoro va bene.\n\nESITO: OK"
    assert answer_problem(answer, request, used_tools=True, in_workspace=True)
    assert not answer_problem(answer, request, used_tools=True, in_workspace=True, in_team=True)


async def test_an_answer_over_the_cap_is_retried_once_in_smaller_pieces(
    client: httpx.AsyncClient, provider: FakeProvider
) -> None:
    provider.fail_models = _FailsOnce("qwen3:8b", TOO_LONG)
    events = await _chat(client, content="ciao")
    assert "escalate" not in [n for n, _ in events]
    assert "a pezzi piccoli" in provider.calls[-1]["messages"][-1].content


def test_the_cap_retry_drops_the_reasoning_for_one_step() -> None:
    from app.services.chat.prepare import Rung
    from app.services.chat.stream import Progress

    rung = Rung("@ollama/qwen3:8b", True, False)

    progress, messages = Progress(), []
    assert not progress.retry_length("risposta vuota", messages, True) and not messages
    assert progress.retry_length(f"errore del modello: {TOO_LONG}", messages, True)
    assert progress.think(rung) is False and len(messages) == 1
    progress.start_step()  # il passo senza è riuscito: il ragionamento torna
    assert progress.think(rung) is True
    # Ci ricade: si sale di gradino, o sull'ultimo si va avanti senza fino alla fine.
    assert not progress.retry_length(TOO_LONG, messages, True)
    assert progress.retry_length(TOO_LONG, messages, True, last_rung=True)
    progress.start_step()
    assert progress.think(rung) is False
    assert not progress.retry_length(TOO_LONG, messages, True, last_rung=True)
    # Se era lungo il testo, il ragionamento resta.
    other = Progress()
    assert other.retry_length(TOO_LONG, [], False) and other.think(rung) is True


def test_names_written_by_the_model_fit_the_conversation() -> None:
    long_id = "call_" + "x" * 100
    one, two = ToolCall(f"{long_id}1", "Leggo il file " * 20, {}), ToolCall(f"{long_id}2", "a", {})
    assert len(one.name) == 64 and len(one.id) == len(two.id) == 64
    assert one.id != two.id and one.id == ToolCall(f"{long_id}1", "b", {}).id
    assert ToolCall("call_1", "read_file", {}).id == "call_1"


def test_tool_errors_get_one_more_try_only_when_there_is_nobody_above() -> None:
    from app.agents.auto import EscalationMonitor
    from app.services.chat.stream import Progress

    progress, messages, monitor = Progress(), [], EscalationMonitor()
    reason = None
    for n in range(3):
        reason = monitor.on_tool_result("create_file", {"content": str(n)}, False)
    assert reason
    assert not progress.retry(reason, messages, False) and not messages  # c'è un gradino sopra
    assert progress.retry(reason, messages, False, monitor)
    assert len(messages) == 1 and monitor.edit_errors == monitor.consecutive_errors == 0
    assert not progress.retry(reason, messages, False, monitor)
    assert not Progress().retry("risposta vuota", [], False, monitor)
