"""Modelli consigliati dalla libreria di Ollama: lettura delle pagine (di prova), scelta
della variante per la GPU, proposta di posizione nella scala, installazione dall'app."""

from pathlib import Path

import httpx
import pytest

from app.llm.library import Variant, best_variant, parse_search, parse_tags
from app.services import model_library as lib
from tests.conftest import parse_sse

DATA = Path(__file__).parent / "data" / "ollama_library"


def test_the_search_page_gives_models_with_capabilities_and_downloads() -> None:
    models = {m.name: m for m in parse_search((DATA / "search_tools.html").read_text())}
    qwen = models["qwen3.8"]
    assert qwen.capabilities == ["thinking", "tools", "vision"]
    assert qwen.downloads == 7_962_304 and qwen.sizes == ["27b"]
    assert qwen.description == "Modello di prova che vede, ragiona & usa gli strumenti."
    assert list(models) == ["qwen3.8", "piccolo-demo"]
    assert models["piccolo-demo"].sizes == ["1.7b", "350m"]


def test_the_tags_page_gives_sizes_without_mac_variants() -> None:
    variants = {v.tag: v.size_gb for v in parse_tags((DATA / "qwen3.8_tags.html").read_text())}
    assert variants["qwen3.8:27b"] == 18 and variants["qwen3.8:27b-q8_0"] == 30
    assert variants["qwen3.8:mini"] == 0.5  # dimensione in MB
    assert not any("mlx" in t or "nvfp4" in t for t in variants)


def test_the_biggest_variant_that_fits_the_gpu() -> None:
    variants = [Variant("m:9b", 5.6, "128K"), Variant("m:9b-q8_0", 9.5, "128K"),
                Variant("m:27b", 18, "128K")]  # fmt: skip
    assert best_variant(variants, 15.9).tag == "m:9b-q8_0"  # type: ignore[union-attr]
    assert best_variant(variants, 6.0) is None  # nemmeno il più piccolo con il margine
    assert best_variant(variants, None).tag == "m:9b"  # type: ignore[union-attr]


def test_the_suggested_position_goes_from_the_fastest_to_the_most_capable() -> None:
    """Visto dal vivo: un 27B da 36 s a compito, 8 su 8, suggerito come primo gradino: ogni
    richiesta partiva dal modello più lento."""
    ladder = ["@ollama/qwen3:8b", "@ollama/qwen3:8b+think", "@ollama/mistral-small:24b",
              "@claude-code/claude-opus-5-5"]  # fmt: skip
    scores = {"qwen3:8b": {"passed": 6, "total": 8, "seconds": 5},
              "qwen3:8b+think": {"passed": 7, "total": 8, "seconds": 26},
              "mistral-small:24b": {"passed": 5, "total": 8, "seconds": 14}}  # fmt: skip
    fast = lib.suggest_position(
        ladder, {**scores, "new:9b": {"passed": 7, "total": 8, "seconds": 9}}, "new:9b"
    )
    assert fast["position"] == 1 and "più veloce di qwen3:8b+think" in fast["reason"]
    slow = lib.suggest_position(
        ladder, {**scores, "big:27b": {"passed": 8, "total": 8, "seconds": 36}}, "big:27b"
    )
    assert slow["position"] == 3 and slow["reason"].endswith("prima del cloud")
    useless = lib.suggest_position(
        ladder, {**scores, "mid:9b": {"passed": 6, "total": 8, "seconds": 8}}, "mid:9b"
    )
    assert useless["position"] is None and useless["reason"].startswith("non serve: qwen3:8b")
    zero = lib.suggest_position(
        ladder, {**scores, "tev:4b": {"passed": 0, "total": 8, "seconds": 0}}, "tev:4b"
    )
    assert zero["position"] is None


def test_the_recommended_ladder_keeps_only_the_rungs_nobody_beats() -> None:
    ladder = ["@ollama/big:27b", "@ollama/qwen3:8b", "@ollama/qwen3:8b+think", "@ollama/mimo:9b",
              "@ollama/nuovo:7b", "@ollama/tev:4b", "@claude-code/opus"]  # fmt: skip
    scores = {"big:27b": {"passed": 8, "total": 8, "seconds": 36},
              "qwen3:8b": {"passed": 6, "total": 8, "seconds": 5},
              "qwen3:8b+think": {"passed": 7, "total": 8, "seconds": 26},
              "mimo:9b": {"passed": 7, "total": 8, "seconds": 8},
              "tev:4b": {"passed": 0, "total": 8, "seconds": 0}}  # fmt: skip
    result = lib.recommended_ladder(ladder, scores)
    assert result["ladder"] == ["@ollama/qwen3:8b", "@ollama/mimo:9b", "@ollama/big:27b",
                                "@ollama/nuovo:7b", "@claude-code/opus"]  # fmt: skip
    assert {r["entry"] for r in result["removed"]} == {"@ollama/qwen3:8b+think", "@ollama/tev:4b"}
    assert result["changed"]
    assert not lib.recommended_ladder(result["ladder"], scores)["changed"]


async def test_the_library_page_marks_installed_and_the_pull_installs_and_starts_the_bench(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    import app.llm.library as library

    async def fake_catalog(vram, refresh=False):  # noqa: ANN001, ANN202
        return {"items": [{"name": "ornith", "tag": "ornith:9b", "size_gb": 6.6, "fits": True,
                           "capabilities": ["tools"], "downloads": 10, "description": "x",
                           "sizes": ["9b"], "context": "128K", "smallest_gb": 6.6}],
                "error": None, "fetched_at": 0, "vram_gb": vram, "source": "test"}  # fmt: skip

    class Ollama:
        base_url = "http://ollama.test"
        models: list[dict] = []

    async def local(session):  # noqa: ANN001, ANN202
        return Ollama()

    async def installed(provider):  # noqa: ANN001, ANN202
        return {"qwen3:8b"}

    async def pull(provider, model):  # noqa: ANN001, ANN202
        yield {"status": "pulling manifest", "completed": None, "total": None}
        yield {"status": "downloading", "completed": 50, "total": 100}
        yield {"status": "success", "completed": None, "total": None}

    async def add(session, provider, model):  # noqa: ANN001, ANN202
        caps = ["decision"] if model == "tev1:4b" else ["completion", "tools"]
        return {"id": model, "capabilities": caps}

    started: list[str] = []
    monkeypatch.setattr(library, "catalog", fake_catalog)
    monkeypatch.setattr(lib, "local_ollama", local)
    monkeypatch.setattr(lib, "installed_models", installed)
    monkeypatch.setattr(lib, "pull", pull)
    monkeypatch.setattr(lib, "add_to_provider", add)
    monkeypatch.setattr(lib, "start_bench", lambda sm, url, model: started.append(model))

    page = (await client.get("/models/library")).json()
    [item] = page["items"]
    assert item["installed"] is False and item["fits"] and page["can_install"]
    events = parse_sse(
        (await client.post("/models/library/pull", json={"model": "ornith:9b"})).text
    )
    assert [n for n, _ in events] == ["progress", "progress", "progress", "done"]
    assert events[1][1]["completed"] == 50 and started == ["ornith:9b"]
    assert "recommended" in page
    # Un modello che non fa chat: installato, ma niente benchmark (non servirebbe).
    events = parse_sse((await client.post("/models/library/pull", json={"model": "tev1:4b"})).text)
    assert events[-1] == ("done", {"model": "tev1:4b", "bench": lib.NO_CHAT})
    assert started == ["ornith:9b"]
    bad = await client.post("/models/library/pull", json={"model": "rm -rf /"})
    assert bad.status_code == 422  # solo nomi di modello


def test_the_ladder_health_says_what_is_wrong_and_proposes_the_fix() -> None:
    """Visto dal vivo: un modello «decision» nella scala ha fatto fallire il piano, un 27B lento
    era il primo gradino; doveva dirlo l'app."""
    ladder = ["@ollama/big:27b", "@ollama/qwen3:8b", "@ollama/ornith:9b", "@ollama/tev:4b",
              "@ollama/sparito:7b", "@claude-code/opus"]  # fmt: skip
    scores = {"big:27b": {"passed": 8, "total": 8, "seconds": 36},
              "qwen3:8b": {"passed": 6, "total": 8, "seconds": 5},
              "ornith:9b": {"passed": 6, "total": 8, "seconds": 12}}  # fmt: skip
    chat = {"completion", "tools"}
    caps = {
        "@ollama/big:27b": chat,
        "@ollama/qwen3:8b": chat,
        "@ollama/ornith:9b": chat,
        "@ollama/tev:4b": {"decision"},
        "@claude-code/opus": {"completion", "agent"},
    }
    health = lib.ladder_health(ladder, scores, caps)
    assert health is not None
    assert health["ladder"] == ["@ollama/qwen3:8b", "@ollama/big:27b", "@claude-code/opus"]
    text = "\n".join(health["issues"])
    assert "tev:4b non fa chat" in text and "sparito:7b non è installato" in text
    assert "ornith:9b non serve" in text and "la scala parte da big:27b (36 s" in text
    assert lib.ladder_health(health["ladder"], scores, caps) is None  # applicata: niente avvisi
    # Ollama non risponde: i modelli locali mancano tutti, non si propone di toglierli.
    assert lib.ladder_health(["@ollama/qwen3:8b", "@claude-code/opus"], {},
                             {"@claude-code/opus": {"completion", "agent"}}) is None  # fmt: skip


async def test_the_ladder_health_endpoint_applies_only_the_proposal_it_computed(
    client: httpx.AsyncClient,
) -> None:
    await client.put("/settings/auto", json={"ladder": ["llama3:latest", "bge-m3:latest",
                                                         "qwen3:8b"]})  # fmt: skip
    health = (await client.get("/models/ladder-health")).json()
    assert health["healthy"] is False
    assert any("bge-m3:latest non fa chat" in i for i in health["issues"])
    stale = await client.post("/models/ladder-health/apply", json={"current": ["altro"]})
    assert stale.status_code == 409
    applied = (await client.post("/models/ladder-health/apply",
                                 json={"current": health["current"]})).json()  # fmt: skip
    assert applied["applied"] and "bge-m3:latest" not in " ".join(applied["ladder"])
    after = (await client.get("/models/ladder-health")).json()
    # Niente più da applicare; resta il suggerimento sul cloud configurato fuori dalla scala.
    assert after["changed"] is False and after["issues"] == []
    assert any("fuori dalla scala (kimi:cloud)" in h
               for h in after["hints"])  # fmt: skip
    again = (await client.post("/models/ladder-health/apply",
                               json={"current": after["current"]})).json()  # fmt: skip
    assert again["applied"] is False


def test_cloud_hints_for_models_outside_the_ladder_or_without_tools() -> None:
    """Visto dal vivo: Gemini e Groq configurati, fuori dalla scala e senza «strumenti»."""
    ladder = ["@ollama/qwen3:8b", "@gemini/gemini-2.5-pro", "@claude-code/opus"]
    caps = {"@ollama/qwen3:8b": {"completion", "tools"},
            "@gemini/gemini-2.5-pro": {"completion"},
            "@claude-code/opus": {"completion", "agent"}}  # fmt: skip
    outside = {"@gorq/openai/gpt-oss-120b": {"completion"}, "@gorq/whisper-large-v3": {"audio"},
               "@gemini/gemini-embedding-001": {"embedding"}}  # fmt: skip
    hints = lib.cloud_hints(
        ladder, caps, {**outside, "@claude-code/haiku": {"completion", "agent"}}
    )  # Claude Code ha già un modello nella scala: niente suggerimento
    assert hints[0].startswith("gemini-2.5-pro è nella scala ma senza «strumenti»")
    assert hints[1].startswith(
        "gorq: 1 modelli configurati fuori dalla scala (openai/gpt-oss-120b)"
    )
    assert "oggi nessuno ce l'ha" in hints[1] and len(hints) == 2  # whisper ed embedding no
    health = lib.ladder_health(["@ollama/qwen3:8b"], {}, {"@ollama/qwen3:8b": {"completion"}},
                               outside)  # fmt: skip
    assert health is not None and not health["changed"] and health["hints"]


def test_optimize_orders_locals_by_benchmark_and_cloud_by_price() -> None:
    ladder = ["@claude-code/opus", "@ollama/big:27b", "@gemini/pro", "@ollama/qwen3:8b",
              "@ollama/mid:9b", "@ollama/tev:4b", "@gorq/oss-120b", "@ollama/sparito:7b",
              "@ollama/nuovo:7b"]  # fmt: skip
    scores = {"big:27b": {"passed": 8, "total": 8, "seconds": 36},
              "qwen3:8b": {"passed": 6, "total": 8, "seconds": 5},
              "mid:9b": {"passed": 6, "total": 8, "seconds": 12}}  # fmt: skip
    chat = {"completion", "tools"}
    caps = {
        "@claude-code/opus": {"completion", "agent"},
        "@ollama/tev:4b": {"decision"},
        **{e: chat for e in ("@ollama/big:27b", "@gemini/pro", "@ollama/qwen3:8b",
                             "@ollama/mid:9b", "@gorq/oss-120b", "@ollama/nuovo:7b")},
    }  # fmt: skip
    remote = {"@claude-code/opus", "@gemini/pro", "@gorq/oss-120b"}
    prices = {"@gemini/pro": 11.25, "@gorq/oss-120b": 0.75, "@claude-code/opus": None}
    result = lib.optimize_ladder(ladder, scores, caps, remote, prices)
    assert result["ladder"] == ["@ollama/qwen3:8b", "@ollama/big:27b", "@ollama/nuovo:7b",
                                "@gorq/oss-120b", "@gemini/pro", "@claude-code/opus"]  # fmt: skip
    notes = "\n".join(result["notes"])
    assert "tolto tev:4b: non fa chat" in notes and "tolto sparito:7b: non è installato" in notes
    assert "tolto mid:9b" in notes  # superato da qwen3:8b (stessi compiti, più veloce)
    again = lib.optimize_ladder(result["ladder"], scores, caps, remote, prices)
    assert again == {"ladder": result["ladder"], "notes": ["la scala è già in ordine"]}


def test_hint_skips_toolless_models_when_cloud_with_tools_in_ladder():
    """gemma tolto di proposito (senza strumenti) non torna nei consigli se la scala ha già un
    modello cloud che li supporta."""
    ladder = ["@ollama/a", "@gemini/flash"]
    caps_of = {"@ollama/a": {"completion", "tools"}, "@gemini/flash": {"completion", "tools"}}
    outside = {"@openai/gemma-4-31b-it": {"completion"}}
    hints = lib.cloud_hints(ladder, caps_of, outside, remote={"@gemini/flash"})
    assert not any("gemma" in h for h in hints)
    # Senza nessun cloud con strumenti nella scala, il consiglio resta.
    hints = lib.cloud_hints(
        ["@ollama/a"], {"@ollama/a": {"completion", "tools"}}, outside, remote=set()
    )
    assert any("gemma" in h for h in hints)
