"""Modelli in errore: quando saltarli e per quanto tempo."""

from app.runtime import model_health
from app.services import model_library as lib


def test_permanent_and_transient_errors() -> None:
    plan = "OpenAI 400: Tool calling is currently restricted on your plan. Setup a valid billing"
    big = "Groq 413: Request too large for model `openai/gpt-oss-120b` on tokens per minute"
    busy = "Gemini 503: This model is currently experiencing high demand."
    assert model_health.classify(plan) is True and model_health.classify(big) is True
    assert model_health.classify(busy) is False
    assert model_health.classify("risposta vuota") is None
    blocked = model_health.record("@openai/gemma", plan, now=1000)
    assert blocked is not None and blocked.until == 1000 + model_health.PERMANENT_S
    assert model_health.blocked("@openai/gemma", now=2000) is not None
    assert model_health.blocked("@openai/gemma", now=1000 + 3601) is None  # passato
    model_health.record("@gemini/flash", busy, now=1000)
    assert model_health.blocked("@gemini/flash", now=1000 + 121) is None
    assert model_health.record("@x/y", "risposta vuota") is None
    quota = "Gemini 429: You exceeded your current quota, please check your plan"
    assert model_health.classify(quota) is True


def test_a_model_that_keeps_failing_is_skipped_for_longer() -> None:
    """Benchmark del 16 dicembre: il 429 di Groq a ogni revisione, a qualche minuto l'una
    dall'altra. Ogni nuovo errore entro un'ora raddoppia il salto, fino a 30 minuti."""
    model_health.clear()
    limit = "Groq 429: Rate limit reached for model `openai/gpt-oss-120b`"
    lengths = []
    now = 0.0
    for _ in range(6):
        blocked = model_health.record("@groq/gpt-oss", limit, now=now)
        assert blocked is not None
        lengths.append(blocked.until - now)
        now = blocked.until + 60  # torna disponibile, ci si riprova e fallisce di nuovo
    assert lengths == [120, 240, 480, 960, 1800, 1800]
    # Dopo un'ora tranquilla si riparte da 2 minuti.
    again = model_health.record("@groq/gpt-oss", limit, now=now + 3600)
    assert again is not None and again.until - (now + 3600) == 120
    model_health.clear()


def test_blocked_models_appear_in_the_ladder_hints() -> None:
    blocked = model_health.record("@openai/gemma", "OpenAI 400: restricted on your plan")
    hints = lib.cloud_hints(["@openai/gemma"], {"@openai/gemma": {"completion", "tools"}}, {},
                            {"@openai/gemma"}, {"@openai/gemma": blocked})  # fmt: skip
    assert hints[0].startswith("gemma è saltato fino alle")
    assert "Controlla piano, pagamento o chiave" in hints[0]


def test_local_load_failures_never_accumulate_cloud_penalties() -> None:
    model = "@ollama/qwen3:8b"
    now = 1000.0
    for error in (
        "Ollama 500: model requires more system memory (9 GiB) than is available (6 GiB)",
        "CUDA error: out of memory",
        "error loading model: invalid file",
        "failed to load model",
        "Ollama 500: model runner has unexpectedly stopped",
    ):
        blocked = model_health.record_local_load(model, error, now=now)
        assert blocked is not None and not blocked.permanent and blocked.until == now + 120
        now = blocked.until
    assert model_health.record_local_load(model, "Ollama 503: timeout") is None
    assert model_health.record_local_load(model, "Ollama 400: does not support tools") is None


def test_correction_ladder_skips_blocked_models():
    from app.agents.auto import Rung
    from app.services.team.runner import usable_rungs

    model_health.clear()
    good, bad = Rung("@ollama/a", False, False), Rung("@openai/gemma", None, False)
    model_health.record(bad.model, "OpenAI 400: Tool calling is currently restricted on your plan")
    assert usable_rungs([good, bad]) == [good]
    assert usable_rungs([bad]) == [bad]  # niente di meglio: resta com'è
    model_health.clear()


def test_reload_threshold_is_two_seconds():
    from app.services.chat.stream import RELOAD_MS

    assert RELOAD_MS == 2000
