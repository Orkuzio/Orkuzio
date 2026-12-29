"""Il prompt delle immagini riscritto da un modello locale."""

from app.llm.base import ModelInfo, ProviderError, TextDelta
from app.services.chat import image_prompt


def model(name: str, remote: bool = False, capabilities: tuple[str, ...] = ("completion",)):
    return ModelInfo(name, "o", list(capabilities), remote=remote)


class Writer:
    def __init__(self, answer: str | Exception) -> None:
        self.answer = answer
        self.system = ""
        self.unloaded: list[str] = []

    async def list_models(self):  # noqa: ANN202
        return [model("@ollama/qwen3:8b")]

    async def chat_stream(self, name, messages, **_):  # noqa: ANN001, ANN202
        self.system = messages[0].content
        if isinstance(self.answer, Exception):
            raise self.answer
        yield TextDelta(self.answer)

    async def unload(self, name: str) -> None:
        self.unloaded.append(name)


async def test_the_prompt_is_rewritten_and_the_model_leaves_the_gpu() -> None:
    writer = Writer('<think>hmm</think>\nPrompt: "A cat on a red roof at sunset"')
    got = await image_prompt.enhance(writer, "un gatto sul tetto", editing=False)  # type: ignore[arg-type]
    assert got == "A cat on a red roof at sunset"
    assert writer.system == image_prompt.GENERATE
    assert writer.unloaded == ["@ollama/qwen3:8b"]


async def test_an_edit_is_only_translated() -> None:
    writer = Writer("Add snow")
    assert await image_prompt.enhance(writer, "aggiungi la neve", editing=True) == "Add snow"  # type: ignore[arg-type]
    assert writer.system == image_prompt.EDIT


async def test_if_the_model_fails_the_original_is_used() -> None:
    writer = Writer(ProviderError("giù"))
    assert await image_prompt.enhance(writer, "x", editing=False) is None  # type: ignore[arg-type]
    assert writer.unloaded  # anche così la memoria si libera


def test_only_local_text_models_are_used() -> None:
    assert image_prompt.choose_model([model("@x/qwen3:8b", remote=True)]) is None
    assert image_prompt.choose_model([model("@o/bge-m3", capabilities=("embedding",))]) is None
    both = [model("@o/ornith-1.5:9b"), model("@o/qwen3:8b")]
    assert image_prompt.choose_model(both) == "@o/qwen3:8b"
