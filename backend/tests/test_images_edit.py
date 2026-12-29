"""Fase 5: modifica su istruzione (Qwen-Image 2.1) e maschera per ridisegnare una zona."""

import httpx

from app.llm.images import (
    EDIT_CAPABILITY,
    ComfyUIProvider,
    ImageRequest,
    build_qwen21_workflow,
    build_workflow,
    is_qwen21,
)
from tests.test_images import PNG

QWEN = "qwen_image_2.1_turbo_int8_convrot.safetensors"
EXTRAS = {
    "text_encoder": "qwen3vl_8b_int8_convrot.safetensors",
    "vae": "qwen_image_2.1_vae_bf16.safetensors",
}


def _types(workflow: dict) -> set[str]:  # type: ignore[type-arg]
    return {n["class_type"] for n in workflow.values()}


def test_mask_repaints_only_the_zone() -> None:
    req = ImageRequest("una barca", source=PNG, strength=0.9, mask=PNG)
    z = build_workflow(
        "z_image_turbo_bf16.safetensors",
        "z-image",
        req,
        1,
        {"text_encoder": "qwen_3_4b.safetensors", "vae": "ae.safetensors"},
        "src.png",
        "mask.png",
    )
    assert {"SetLatentNoiseMask", "ImageToMask", "GrowMask", "ImageCompositeMasked"} <= _types(z)
    assert z["8"]["inputs"]["latent_image"] == ["34", 0]  # il campionatore vede la maschera
    assert z["10"]["inputs"]["images"] == ["36", 0]  # e il risultato è incollato sull'originale
    assert z["36"]["inputs"]["destination"] == ["21", 0] and z["36"]["inputs"]["mask"] == ["33", 0]
    plain = build_workflow("juggernautXL_version2.safetensors", "sdxl", req, 1, {}, "src.png", None)
    assert "SetLatentNoiseMask" not in _types(plain)


def test_qwen21_edit_follows_the_official_template() -> None:
    req = ImageRequest("aggiungi la neve sul tetto", source=PNG, quality="medium")
    w = build_qwen21_workflow(QWEN, req, 7, EXTRAS, "src.png")
    encode = w["5"]["inputs"]
    assert w["2"]["inputs"] == {
        "clip_name": EXTRAS["text_encoder"],
        "type": "qwen_image",
        "device": "default",
    }
    assert encode["images.image_1"] == ["21", 0] and encode["resolution"] == 0
    assert encode["prompt"] == "aggiungi la neve sul tetto"
    assert w["11"]["inputs"]["latent_image"] == ["5", 2]  # la tela segue l'immagine
    assert w["7"]["inputs"]["cfg"] == 1.0 and w["10"]["inputs"]["noise_seed"] == 7
    assert "KSampler" not in _types(w)
    masked = build_qwen21_workflow(
        QWEN, ImageRequest("x", source=PNG, mask=PNG), 1, EXTRAS, "s.png", "m.png"
    )
    assert masked["13"]["inputs"]["images"] == ["36", 0]
    text = build_qwen21_workflow(QWEN, ImageRequest("un faro", width=1216, height=832), 1, EXTRAS)
    assert text["6"]["class_type"] == "EmptyLatentImage" and text["6"]["inputs"]["width"] == 1216
    assert "images.image_1" not in text["5"]["inputs"]


def test_only_turbo_safetensors_are_qwen21() -> None:
    assert is_qwen21(QWEN)
    assert not is_qwen21("qwen-image-2.1-turbo-Q4_K_M.gguf")  # serve un nodo che non c'è
    assert not is_qwen21("qwen_image_2.1_int8_convrot.safetensors")  # base: altri passi


async def test_discovery_offers_instruction_editing_only_when_complete() -> None:
    folders = {
        "/models/checkpoints": [],
        "/models/diffusion_models": [QWEN],
        "/models/text_encoders": ["qwen3vl_8b_int8_convrot.safetensors"],
        "/models/vae": ["qwen_image_2.1_vae_bf16.safetensors"],
    }

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=folders.get(request.url.path, []))

    def provider() -> ComfyUIProvider:
        return ComfyUIProvider(
            "http://c.test",
            client=httpx.AsyncClient(
                transport=httpx.MockTransport(handler), base_url="http://c.test"
            ),
        )

    [model] = await provider().discover()
    assert model.id == QWEN and EDIT_CAPABILITY in model.capabilities
    folders["/models/text_encoders"] = []  # senza encoder non si offre
    assert await provider().discover() == []
