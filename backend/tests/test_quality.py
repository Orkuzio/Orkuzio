"""Punto 7: benchmark della scala Auto dai dati reali e valutazione delle risposte."""

import httpx
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.models import Conversation, Message
from app.evals import CaseResult, Report, judge_answers
from app.llm.base import TextDelta, Usage
from app.services.benchmark import Cell, category, propose
from tests.conftest import FakeProvider


def test_category_follows_the_routing_signals() -> None:
    assert category("ciao") == "semplici"
    assert category("analizza perché fallisce") == "medie"
    assert category("analizza perché\nTraceback (most recent call last)") == "difficili"


def test_proposal_keeps_cloud_last_and_promotes_fast_reliable_rungs() -> None:
    ladder = ["slow", "flaky", "fast", "new", "@cloud/big"]
    overall = {
        "slow": Cell(starts=10, successes=8, tokens=200, gen_ms=20_000),  # 10 tok/s
        "flaky": Cell(starts=10, successes=1, tokens=500, gen_ms=5_000),
        "fast": Cell(starts=10, successes=9, tokens=1000, gen_ms=10_000),  # 100 tok/s
        "new": Cell(starts=2, successes=2),
        "@cloud/big": Cell(starts=20, successes=20, tokens=9999, gen_ms=1000),
    }
    order, reasons = propose(ladder, overall, remote={"@cloud/big"})
    assert order == ["fast", "slow", "new", "flaky", "@cloud/big"]
    assert "pochi dati" in reasons["new"] and "in fondo" in reasons["flaky"]
    assert "sempre dopo i locali" in reasons["@cloud/big"]


async def test_benchmark_endpoint_reads_real_turns(
    client: httpx.AsyncClient, sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    async with sessionmaker() as session:
        conversation = Conversation(title="x", model="auto")
        session.add(conversation)
        await session.flush()
        for i in range(6):
            session.add(Message(conversation_id=conversation.id, role="user", content="ciao"))
            session.add(
                Message(
                    conversation_id=conversation.id,
                    role="assistant",
                    content="ok",
                    tokens_out=100,
                    gen_ms=2000,
                    meta={
                        "auto": {
                            "start": "@ollama/qwen3:8b",
                            "end": "@ollama/qwen3:8b" if i else "@ollama/gemma3:12b",
                        }
                    },
                )
            )
        await session.commit()
    body = (await client.get("/settings/auto/benchmark")).json()
    assert body["turns"] == 6
    cell = body["categories"]["semplici"]["@ollama/qwen3:8b"]
    assert cell["starts"] == 6 and cell["successes"] == 5 and cell["tok_s"] == 50.0
    toggled = (await client.post("/settings/auto/benchmark", json={"auto_apply": True})).json()
    assert toggled["auto_apply"] is True


async def test_answers_are_judged_on_expected_words(provider: FakeProvider) -> None:
    report = Report(
        [
            CaseResult(
                "Dove si converte?",
                "files",
                "w",
                ["a.ts"],
                expect_answer=["amountToMinutes", "conversion.ts"],
                context=["conversion.ts: ..."],
            ),
            CaseResult(
                "Dove si arrotonda?",
                "files",
                "w",
                ["m.ts"],
                expect_answer=["money.ts"],
                context=["money.ts: ..."],
            ),
            CaseResult("Senza attesa", "files", "w", ["x.ts"]),
        ]
    )
    provider.turns = [
        [TextDelta("È amountToMinutes in src/domain/conversion.ts."), Usage(1, 1, 1)],
        [TextDelta("Nel file utils.ts."), Usage(1, 1, 1)],
    ]
    judged = await judge_answers(report, provider, "qwen3:8b")
    assert [c.correct for c in judged.cases] == [True, False, None]
    assert judged.cases[1].missing == ["money.ts"]
    assert judged.answer_rate == 0.5
    assert "context" not in judged.as_dict()["cases"][0]


def test_docs_and_tests_rank_behind_source_unless_asked() -> None:
    from app.indexer.service import DOC_WEIGHT, TEST_WEIGHT, file_weights

    where = file_weights("Dove si calcola il totale con IVA?")
    assert where("src/app/budget/budget.service.ts") == 1.0
    assert where("src/app/budget/budget.service.spec.ts") == TEST_WEIGHT
    assert where("tests/test_cart.py") == TEST_WEIGHT
    assert where("docs/DOCUMENTATION.md") == DOC_WEIGHT and where("README.md") == DOC_WEIGHT
    assert file_weights("quale test copre il totale?")("src/a.spec.ts") == 1.0
    assert file_weights("cosa dice la documentazione sul budget?")("docs/PIANO.md") == 1.0


def test_quality_gate_blocks_thresholds_and_regressions(tmp_path) -> None:  # noqa: ANN001
    from app.evals import append_history, gate, read_history

    thresholds = {"hit_rate": 0.9, "mrr": 0.8, "answer_rate": 0.7, "max_drop": 0.05}
    ok, failures = gate({"hit_rate": 1.0, "mrr": 0.88, "answer_rate": 0.75}, thresholds, [])
    assert ok and failures == []
    low, why = gate({"hit_rate": 0.85, "mrr": 0.88, "answer_rate": None}, thresholds, [])
    assert not low and "hit_rate 0.850 sotto la soglia 0.900" in why[0]
    history_file = tmp_path / "h.jsonl"
    append_history(history_file, {"passed": True, "metrics": {"hit_rate": 1.0, "mrr": 0.95}})
    append_history(history_file, {"passed": False, "metrics": {"hit_rate": 0.5, "mrr": 0.1}})
    history = read_history(history_file)
    # Sopra le soglie, ma in calo rispetto all'ultima esecuzione superata (non a quella fallita).
    drop, why = gate({"hit_rate": 1.0, "mrr": 0.85}, thresholds, history)
    assert not drop and why == ["mrr sceso da 0.950 a 0.850"]
