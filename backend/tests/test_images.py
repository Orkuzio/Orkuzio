import base64
import json

import httpx
import pytest

from app.llm.base import ModelInfo, ProviderError
from app.llm.images import (
    ComfyUIProvider,
    GeneratedImage,
    ImageRequest,
    ImageResult,
    build_workflow,
    openai_generate_images,
    snap,
    template_for_checkpoint,
)
from app.llm.registry import ConfiguredProvider
from tests.conftest import FakeProvider, parse_sse

PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
)


def test_templates_and_sizes() -> None:
    assert template_for_checkpoint("juggernautXL_version2.safetensors") == "sdxl"
    assert template_for_checkpoint("flux1-schnell.safetensors") == "flux-schnell"
    assert template_for_checkpoint("flux1-dev-fp8.safetensors") == "flux-dev"
    assert (snap(1000), snap(100), snap(5000)) == (1024, 256, 2048)

    req = ImageRequest("una volpe", width=1216, height=832, quality="high", n=2)
    sdxl = build_workflow("jugg.safetensors", "sdxl", req, 7, {})
    assert sdxl["5"]["inputs"]["steps"] == 40 and sdxl["5"]["inputs"]["seed"] == 7
    assert sdxl["4"]["class_type"] == "EmptyLatentImage"
    assert sdxl["4"]["inputs"] == {"width": 1216, "height": 832, "batch_size": 2}
    assert "blurry" in sdxl["3"]["inputs"]["text"]

    flux = build_workflow(
        "flux1-schnell.safetensors", "flux-schnell", ImageRequest("x", quality="low"), 1, {}
    )
    assert flux["4"]["class_type"] == "EmptySD3LatentImage" and flux["5"]["inputs"]["steps"] == 2

    extras = {"text_encoder": "qwen_3_4b.safetensors", "vae": "ae.safetensors"}
    z = build_workflow("z_image_turbo_bf16.safetensors", "z-image", ImageRequest("x"), 1, extras)
    assert z["2"]["inputs"]["clip_name"] == "qwen_3_4b.safetensors"
    assert z["8"]["inputs"]["steps"] == 8 and z["8"]["inputs"]["sampler_name"] == "res_multistep"


def comfy_handler(history_status: str = "success", node_errors: bool = False):  # noqa: ANN201
    seen: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        folders = {
            "/models/checkpoints": [
                "juggernautXL_version2.safetensors",
                "flux1-schnell.safetensors",
            ],
            "/models/diffusion_models": ["z_image_turbo_bf16.safetensors"],
            "/models/text_encoders": ["qwen_3_4b.safetensors"],
            "/models/vae": ["ae.safetensors"],
        }
        if path in folders:
            return httpx.Response(200, json=folders[path])
        if path == "/prompt":
            seen["workflow"] = json.loads(request.content)["prompt"]
            if node_errors:
                return httpx.Response(400, json={
                    "error": {"message": "Prompt outputs failed validation"},
                    "node_errors": {"1": {"class_type": "CheckpointLoaderSimple",
                                          "errors": [{"message": "Value not in list"}]}},
                })  # fmt: skip
            return httpx.Response(200, json={"prompt_id": "p1"})
        if path == "/history/p1":
            outputs = {"7": {"images": [{"filename": "a.png", "subfolder": "", "type": "output"}]}}
            status = {
                "completed": history_status == "success",
                "status_str": history_status,
                "messages": [["execution_error", {"exception_message": "CUDA out of memory"}]],
            }
            return httpx.Response(200, json={"p1": {"status": status, "outputs": outputs}})
        if path == "/view":
            return httpx.Response(200, content=PNG, headers={"content-type": "image/png"})
        if path == "/upload/image":
            seen["upload"] = request.content
            return httpx.Response(
                200, json={"name": "aiorch-src.png", "subfolder": "", "type": "input"}
            )
        return httpx.Response(404)

    return handler, seen


def comfy(handler) -> ComfyUIProvider:  # noqa: ANN001
    return ComfyUIProvider(
        "http://127.0.0.1:8188",
        client=httpx.AsyncClient(
            transport=httpx.MockTransport(handler), base_url="http://127.0.0.1:8188"
        ),
    )


async def test_comfyui_discovery() -> None:
    handler, _ = comfy_handler()
    models = await comfy(handler).discover()
    assert [(m.id, m.description) for m in models] == [
        ("flux1-schnell.safetensors", "Flux schnell"),
        ("juggernautXL_version2.safetensors", "SDXL"),
        ("z_image_turbo_bf16.safetensors", "Z-Image Turbo"),
    ]
    assert all(m.capabilities == ["image_generation"] and not m.remote for m in models)


async def test_comfyui_generation_flow() -> None:
    handler, seen = comfy_handler()
    result = await comfy(handler).generate_images(
        "juggernautXL_version2.safetensors", ImageRequest("una volpe", quality="low", seed=3)
    )
    assert [img.data for img in result.images] == [PNG]
    assert result.details == {"width": 1024, "height": 1024, "quality": "low", "steps": 15,
                              "seed": 3, "family": "SDXL"}  # fmt: skip
    workflow = seen["workflow"]
    assert isinstance(workflow, dict) and workflow["2"]["inputs"]["text"] == "una volpe"


async def test_comfyui_errors_are_readable() -> None:
    handler, _ = comfy_handler(node_errors=True)
    with pytest.raises(ProviderError, match="CheckpointLoaderSimple: Value not in list"):
        await comfy(handler).generate_images("juggernautXL_version2.safetensors", ImageRequest("x"))
    handler, _ = comfy_handler(history_status="error")
    with pytest.raises(ProviderError, match="CUDA out of memory"):
        await comfy(handler).generate_images("juggernautXL_version2.safetensors", ImageRequest("x"))
    handler, _ = comfy_handler()
    with pytest.raises(ProviderError, match="non installato"):
        await comfy(handler).generate_images("sconosciuto.safetensors", ImageRequest("x"))


async def test_openai_images_api() -> None:
    seen: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.update(json.loads(request.content))
        return httpx.Response(200, json={"data": [{"b64_json": base64.b64encode(PNG).decode()}]})

    client = httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url="https://x.test/v1/"
    )
    result = await openai_generate_images(
        client,
        "OpenAI",
        "gpt-image-1",
        ImageRequest("a fox", width=1536, height=1024, quality="high"),
    )
    assert result.images[0].data == PNG
    assert seen == {"model": "gpt-image-1", "prompt": "a fox", "size": "1536x1024",
                    "quality": "high", "n": 1}  # fmt: skip

    failing = httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda r: httpx.Response(400, json={"error": {"message": "Invalid size"}})
        ),
        base_url="https://x.test/v1/",
    )
    with pytest.raises(ProviderError, match="OpenAI 400: Invalid size"):
        await openai_generate_images(failing, "OpenAI", "gpt-image-1", ImageRequest("x"))


class FakeImageProvider:
    def __init__(self) -> None:
        self.requests: list[tuple[str, ImageRequest]] = []

    async def aclose(self) -> None:
        pass

    async def generate_images(self, model: str, req: ImageRequest) -> ImageResult:
        self.requests.append((model, req))
        return ImageResult(
            [GeneratedImage(PNG)] * req.n, 1234,
            {"width": req.width, "height": req.height, "quality": req.quality, "steps": 8},
        )  # fmt: skip


@pytest.fixture
async def image_provider(client: httpx.AsyncClient) -> FakeImageProvider:
    registry = client._transport.app.state.provider  # type: ignore[attr-defined]  # noqa: SLF001
    fake = FakeImageProvider()
    models = [
        ModelInfo("@img/z-image", "img", ["image_generation"]),
        ModelInfo("@cloudimg/gpt-image", "cloudimg", ["image_generation"], remote=True),
    ]
    await registry.set_configured([
        *registry.configured.values(),
        ConfiguredProvider("img", "ComfyUI", False, fake, [models[0]], kind="comfyui"),
        ConfiguredProvider("cloudimg", "OpenAI", True, fake, [models[1]]),
    ])  # fmt: skip
    return fake


async def test_image_mode_in_chat(
    client: httpx.AsyncClient, image_provider: FakeImageProvider, provider: FakeProvider
) -> None:
    response = await client.post("/chat", json={
        "model": "@img/z-image", "content": "una volpe nella neve",
        "image": {"width": 1216, "height": 832, "quality": "high", "n": 2, "enhance": False},
    })  # fmt: skip
    events = parse_sse(response.text)
    assert [n for n, _ in events] == ["meta", "image_status", "images", "done"]
    model, req = image_provider.requests[-1]
    assert model == "z-image" and (req.prompt, req.width, req.height, req.quality, req.n) == (
        "una volpe nella neve", 1216, 832, "high", 2)  # fmt: skip
    attachments = dict(events)["images"]["attachments"]
    assert len(attachments) == 2 and attachments[0]["kind"] == "image"
    served = await client.get(f"/attachments/{attachments[0]['id']}/content")
    assert served.content == PNG
    done = dict(events)["done"]
    assert done["image"]["n"] == 2 and done["image"]["steps"] == 8 and done["duration_ms"] == 1234

    conv_id = events[0][1]["conversation_id"]
    conv = (await client.get(f"/conversations/{conv_id}")).json()
    assert conv["model"] == "auto"  # la conversazione non diventa "di immagini"
    reply = conv["messages"][-1]
    assert reply["role"] == "assistant" and len(reply["attachment_ids"]) == 2
    assert reply["meta"]["image"]["quality"] == "high"

    # Poi si chatta normalmente: il modello di testo sa che sono state generate immagini.
    await client.post("/chat", json={"conversation_id": conv_id, "model": "qwen3:8b",
                                     "content": "descrivile"})  # fmt: skip
    history = provider.calls[-1]["messages"]
    assert any("Generated 2 image(s)" in m.content for m in history if m.role == "assistant")


async def test_the_local_image_gets_the_rewritten_prompt(
    client: httpx.AsyncClient,
    image_provider: FakeImageProvider,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def rewrite(_: object, prompt: str, *, editing: bool, video: bool = False) -> str:
        return f"A detailed photo of: {prompt}"

    monkeypatch.setattr("app.services.chat.images.enhance", rewrite)
    events = parse_sse(
        (await client.post("/chat", json={
            "model": "@img/z-image", "content": "una volpe", "image": {},
        })).text
    )  # fmt: skip
    _, req = image_provider.requests[-1]
    assert req.prompt == "A detailed photo of: una volpe"
    assert dict(events)["done"]["image"]["prompt"] == req.prompt
    # Nella conversazione resta quello che ha scritto l'utente.
    conv = (await client.get(f"/conversations/{events[0][1]['conversation_id']}")).json()
    assert conv["messages"][0]["content"] == "una volpe"
    assert conv["messages"][-1]["meta"]["image"]["prompt"] == req.prompt


async def test_image_mode_checks(
    client: httpx.AsyncClient,
    image_provider: FakeImageProvider,
    tmp_path,
    settings,  # noqa: ANN001
) -> None:
    not_image = await client.post("/chat", json={
        "model": "qwen3:8b", "content": "x", "image": {}})  # fmt: skip
    assert not_image.status_code == 422 and "non genera immagini" in not_image.json()["detail"]
    empty = await client.post("/chat", json={"model": "@img/z-image", "content": " ", "image": {}})
    assert empty.status_code == 422

    settings.workspace_roots = [str(tmp_path)]
    ws = await client.post("/workspaces", json={"name": "L", "root_path": str(tmp_path)})
    remote = await client.post(
        "/chat",
        json={"workspace_id": ws.json()["id"], "model": "@cloudimg/gpt-image", "content": "x",
              "image": {}},
    )  # fmt: skip
    assert remote.status_code == 422 and "solo locale" in remote.json()["detail"]


async def test_auto_uses_default_image_model(
    client: httpx.AsyncClient, image_provider: FakeImageProvider
) -> None:
    saved = await client.put(
        "/settings/images",
        json={"model": "@cloudimg/gpt-image", "width": 1536, "height": 1024, "quality": "low"},
    )
    assert saved.json()["quality"] == "low"
    assert (await client.get("/settings/images")).json()["model"] == "@cloudimg/gpt-image"
    response = await client.post("/chat", json={"model": "auto", "content": "x", "image": {}})
    assert parse_sse(response.text)[0][1]["model"] == "@cloudimg/gpt-image"


async def test_models_endpoint_filters_by_capability(
    client: httpx.AsyncClient, image_provider: FakeImageProvider
) -> None:
    text = [m["name"] for m in (await client.get("/models")).json()["models"]]
    images = (await client.get("/models", params={"capability": "image_generation"})).json()
    assert "@img/z-image" not in text
    assert [m["name"] for m in images["models"]] == ["@cloudimg/gpt-image", "@img/z-image"]


def test_edit_workflows_start_from_the_image() -> None:
    req = ImageRequest("rendila notturna", quality="medium", n=2, source=PNG, strength=0.4)
    sdxl = build_workflow("jugg.safetensors", "sdxl", req, 1, {}, "src.png")
    assert "4" not in sdxl  # niente latente vuoto
    assert sdxl["20"] == {"class_type": "LoadImage", "inputs": {"image": "src.png"}}
    assert sdxl["22"]["inputs"]["vae"] == ["1", 2]
    assert sdxl["23"]["inputs"]["amount"] == 2
    assert sdxl["5"]["inputs"]["latent_image"] == ["23", 0]
    assert sdxl["5"]["inputs"]["denoise"] == 0.4
    assert sdxl["5"]["inputs"]["steps"] == round(25 / 0.4)  # più passi con poca forza
    z = build_workflow(
        "z_image.safetensors",
        "z-image",
        ImageRequest("x", source=PNG),
        1,
        {"text_encoder": "t", "vae": "v"},
        "src.png",
    )
    assert "7" not in z and z["8"]["inputs"]["latent_image"] == ["22", 0]
    assert z["22"]["inputs"]["vae"] == ["3", 0]


async def test_comfyui_edit_uploads_the_source() -> None:
    handler, seen = comfy_handler()
    result = await comfy(handler).generate_images(
        "juggernautXL_version2.safetensors",
        ImageRequest("rendila notturna", quality="low", seed=3, source=PNG, strength=0.5),
    )
    assert PNG in seen["upload"]  # type: ignore[operator]
    workflow = seen["workflow"]
    assert isinstance(workflow, dict) and workflow["20"]["inputs"]["image"] == "aiorch-src.png"
    assert result.details["edit"] is True and result.details["strength"] == 0.5
    assert "width" not in result.details


async def test_openai_image_edit() -> None:
    seen: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["path"] = request.url.path
        seen["body"] = request.content
        return httpx.Response(200, json={"data": [{"b64_json": base64.b64encode(PNG).decode()}]})

    client = httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url="https://x.test/v1/"
    )
    result = await openai_generate_images(
        client, "OpenAI", "gpt-image-1", ImageRequest("aggiungi un cappello", source=PNG)
    )
    assert seen["path"] == "/v1/images/edits"
    assert b"aggiungi un cappello" in seen["body"] and PNG in seen["body"]  # type: ignore[operator]
    assert result.details == {"quality": "medium", "edit": True}


async def test_edit_an_image_in_the_chat(
    client: httpx.AsyncClient, image_provider: FakeImageProvider
) -> None:
    # 1. Un'immagine allegata in modalità Immagine viene modificata.
    upload = await client.post("/attachments", files={"file": ("foto.png", PNG, "image/png")})
    events = parse_sse(
        (
            await client.post(
                "/chat",
                json={
                    "model": "@img/z-image",
                    "content": "rendila notturna",
                    "attachment_ids": [upload.json()["id"]],
                    "image": {"strength": 0.3, "enhance": False},
                },
            )
        ).text
    )
    _, req = image_provider.requests[-1]
    assert req.source == PNG and req.strength == 0.3 and req.prompt == "rendila notturna"
    conv_id = events[0][1]["conversation_id"]
    generated = dict(events)["images"]["attachments"][0]["id"]

    # 2. Si modifica di nuovo l'immagine appena generata.
    await client.post(
        "/chat",
        json={
            "conversation_id": conv_id,
            "model": "@img/z-image",
            "content": "aggiungi la luna",
            "image": {"source_id": generated},
        },
    )
    _, req = image_provider.requests[-1]
    assert req.source == PNG and req.strength == 0.7
    conv = (await client.get(f"/conversations/{conv_id}")).json()
    assert conv["messages"][-1]["meta"]["image"]["source_id"] == generated

    # 3. Senza immagini si genera da zero; un'immagine di un'altra conversazione no.
    fresh = parse_sse(
        (
            await client.post(
                "/chat", json={"model": "@img/z-image", "content": "una volpe", "image": {}}
            )
        ).text
    )
    assert image_provider.requests[-1][1].source is None and fresh[-1][0] == "done"
    other = await client.post(
        "/chat",
        json={
            "conversation_id": fresh[0][1]["conversation_id"],
            "model": "@img/z-image",
            "content": "x",
            "image": {"source_id": generated},
        },
    )
    assert other.status_code == 422 and "non è in questa conversazione" in other.json()["detail"]
