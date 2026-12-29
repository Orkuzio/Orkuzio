"""Riscrittura del prompt per i modelli di immagini locali.

Ai modelli di diffusione serve una descrizione concreta in inglese; l'utente scrive due parole in
italiano. Un modello di testo locale fa il passaggio, poi si toglie dalla memoria: la GPU serve
all'immagine. Se qualcosa va storto si usa il testo dell'utente così com'è.
"""

import asyncio
import logging
import re

from app.llm.base import ChatMessage, ModelInfo, ModelProvider, ProviderError, TextDelta

log = logging.getLogger(__name__)

# In ordine di preferenza: piccoli, veloci e bravi con l'italiano.
PREFERRED = ("qwen3:8b", "llama3.1:8b", "ornith-1.5:9b")
TIMEOUT_S = 90
NUM_CTX = 4096
MAX_CHARS = 900

GENERATE = """You turn an image request into a prompt for a text-to-image model.
Write in English. Keep the subject exactly as the user described it: no adjectives about its
colour, breed, age, size or looks unless the user wrote them. Add only what surrounds it:
setting, framing, light, photographic style. Daylight unless the user says otherwise.
If the user wants words written in the image, copy them exactly, in quotes, in their language.
Reply with the prompt only: one paragraph, at most 60 words.

Request: un cavallo in un prato
Prompt: A horse standing in a meadow, hills and scattered trees in the background, eye-level
wide shot, bright natural daylight, shallow depth of field, realistic photograph, sharp detail.

Request: una bicicletta blu contro un muro, stile acquerello
Prompt: A blue bicycle leaning against an old plaster wall, cobblestones below, centred side
view, soft daylight, watercolour painting with loose brushstrokes and visible paper texture."""

# Per le modifiche i dettagli inventati cambierebbero parti che l'utente voleva tenere.
EDIT = """Translate this image editing instruction into clear English.
Do not add details, objects or style the user did not ask for.
If the user wants words written in the image, copy them exactly, in quotes, in their language.
Reply with the instruction only, one sentence."""


# Per un video conta cosa si muove, che a un'immagine non serve.
VIDEO = """You turn a video request into a prompt for a text-to-video model. Write in English.
Keep the subject exactly as the user described it, without inventing its colour or looks.
Say what moves and how, then the camera movement, the setting and the light. One continuous
shot of a few seconds. Reply with the prompt only: one paragraph, at most 60 words.

Request: un cavallo in un prato
Prompt: A horse trots across a meadow, grass swaying in the wind, mane moving with each step.
The camera follows it slowly from the side. Hills in the background, bright natural daylight,
realistic footage."""


def choose_model(models: list[ModelInfo]) -> str | None:
    local = [m for m in models if not m.remote and "completion" in m.capabilities]
    for wanted in PREFERRED:
        if found := next((m.name for m in local if m.name.endswith(f"/{wanted}")), None):
            return found
    return next((m.name for m in local if "tools" in m.capabilities), None)


def clean(text: str) -> str:
    """Via il ragionamento, le virgolette intorno e i preamboli come «Prompt:»."""
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip()
    text = re.sub(r"^(?:here(?:'s| is)[^:\n]*:|prompt:)\s*", "", text, flags=re.I)
    text = " ".join(text.split())
    if len(text) > 1 and text[0] == text[-1] == '"':
        text = text[1:-1].strip()
    return text[:MAX_CHARS]


async def enhance(
    provider: ModelProvider, prompt: str, *, editing: bool, video: bool = False
) -> str | None:
    """Il prompt riscritto, o None se si deve usare l'originale."""
    model = choose_model(await provider.list_models())
    if model is None:
        return None
    system = VIDEO if video else EDIT if editing else GENERATE
    messages = [ChatMessage("system", system), ChatMessage("user", prompt)]
    parts: list[str] = []
    try:
        async with asyncio.timeout(TIMEOUT_S):
            async for event in provider.chat_stream(model, messages, think=False, num_ctx=NUM_CTX):
                if isinstance(event, TextDelta):
                    parts.append(event.text)
    except (ProviderError, TimeoutError) as exc:
        log.warning("Prompt immagine non riscritto con %s: %s", model, exc)
        return None
    finally:
        if unload := getattr(provider, "unload", None):
            await unload(model)
    return clean("".join(parts)) or None
