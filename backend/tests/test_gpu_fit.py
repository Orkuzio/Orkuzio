"""Contesto che sta nella GPU per un modello locale (metadati veri di Ollama)."""

from app.llm.gpu_fit import context_that_fits, kv_bytes_per_token

QWEN3_8B = {"qwen3.attention.head_count": 32, "qwen3.attention.head_count_kv": 8,
            "qwen3.attention.key_length": 128, "qwen3.attention.value_length": 128,
            "qwen3.block_count": 36, "qwen3.context_length": 40960,
            "qwen3.embedding_length": 4096}  # fmt: skip
BONSAI_27B = {"qwen35.attention.head_count": 24, "qwen35.attention.head_count_kv": 4,
              "qwen35.attention.key_length": 256, "qwen35.attention.value_length": 256,
              "qwen35.block_count": 64, "qwen35.context_length": 262144,
              "qwen35.full_attention_interval": 4}  # fmt: skip


def test_kv_memory_per_token() -> None:
    assert kv_bytes_per_token(QWEN3_8B) == 36 * 8 * 256 * 2
    assert kv_bytes_per_token(BONSAI_27B) == 64 * 4 * 512 * 2
    # Senza lunghezze delle chiavi: dalla dimensione e dalle teste.
    old = {"llama.block_count": 32, "llama.attention.head_count": 32,
           "llama.attention.head_count_kv": 8, "llama.embedding_length": 4096}  # fmt: skip
    assert kv_bytes_per_token(old) == 32 * 8 * 256 * 2
    assert kv_bytes_per_token({}) is None


def test_the_context_stays_in_the_gpu() -> None:
    """Visto dal vivo: bonsai-2:27b con 131.072 token, 33,7 GB previsti su 16 GB."""
    assert context_that_fits(QWEN3_8B, 5_230_000_000, 15.9) == 32_768  # e sotto i 40.960
    assert context_that_fits(BONSAI_27B, 8_260_000_000, 15.9) == 16_384
    assert context_that_fits(BONSAI_27B, 8_260_000_000, 48.0) == 131_072
    assert context_that_fits(BONSAI_27B, 15_000_000_000, 15.9) == 8_192  # mai sotto il minimo
    assert context_that_fits({}, 1, 15.9) is None


def test_an_8_bit_kv_cache_doubles_the_context() -> None:
    from app.llm.gpu_fit import kv_bytes_from_env, parse_environment

    env = parse_environment(
        'OLLAMA_HOST=0.0.0.0:11434 OLLAMA_FLASH_ATTENTION=1 "OLLAMA_KV_CACHE_TYPE=q8_0"'
    )
    assert kv_bytes_from_env(env) == 1.0
    assert kv_bytes_from_env({"OLLAMA_KV_CACHE_TYPE": "q8_0"}) == 2.0  # senza flash attention: f16
    assert kv_bytes_from_env({}) == 2.0
    assert context_that_fits(BONSAI_27B, 8_260_000_000, 15.9, 1.0) == 32_768
