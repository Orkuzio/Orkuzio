"""Generazione di immagini: ComfyUI (locale) e API immagini compatibili con OpenAI (cloud).

La "qualità" è la stessa per tutti nell'interfaccia (bassa / media / alta): per OpenAI passa
così com'è, per ComfyUI diventa il numero di passi di diffusione, calibrato per famiglia di
modello (un turbo da 8 passi e un SDXL da 25 producono qualità simili).
"""

import asyncio
import base64
import random
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Literal

import httpx

from app.llm.base import ModelInfo, ProviderError, RemoteModel

Quality = Literal["low", "medium", "high"]
QUALITIES: tuple[Quality, ...] = ("low", "medium", "high")
IMAGE_CAPABILITY = "image_generation"
MAX_SIDE = 2048
TIMEOUT_S = 900


@dataclass(frozen=True)
class ImageRequest:
    prompt: str
    width: int = 1024
    height: int = 1024
    quality: Quality = "medium"
    n: int = 1
    seed: int | None = None
    # Modifica di un'immagine: il punto di partenza e quanto cambiarlo (0 = niente, 1 = tutto).
    source: bytes | None = None
    source_mime: str = "image/png"
    strength: float = 0.7
    # Maschera (PNG, bianco = zona da ridisegnare): fuori dalla zona l'immagine resta identica.
    mask: bytes | None = None
    # Solo per i modelli video: durata della clip.
    seconds: int = 3

    @property
    def editing(self) -> bool:
        return self.source is not None


@dataclass(frozen=True)
class GeneratedImage:
    data: bytes
    mime: str = "image/png"


@dataclass
class ImageResult:
    images: list[GeneratedImage]
    duration_ms: int
    # Dettagli mostrati sotto il risultato.
    details: dict[str, Any] = field(default_factory=dict)


def snap(value: int) -> int:
    """Lato valido per i modelli di diffusione: multiplo di 64, tra 256 e MAX_SIDE."""
    return max(256, min(MAX_SIDE, round(value / 64) * 64))


# --- ComfyUI --------------------------------------------------------------------------------

# Passi per qualità e parametri di campionamento per famiglia di modello.
TEMPLATES: dict[str, dict[str, Any]] = {
    "sdxl": {
        "label": "SDXL",
        "steps": {"low": 15, "medium": 25, "high": 40},
        "cfg": 6.0, "sampler": "dpmpp_2m", "scheduler": "karras",
        "negative": "blurry, low quality, deformed, watermark, text",
    },
    "flux-schnell": {
        "label": "Flux schnell",
        "steps": {"low": 2, "medium": 4, "high": 8},
        "cfg": 1.0, "sampler": "euler", "scheduler": "simple", "negative": "",
    },
    "flux-dev": {
        "label": "Flux dev",
        "steps": {"low": 12, "medium": 20, "high": 30},
        "cfg": 1.0, "sampler": "euler", "scheduler": "simple", "negative": "",
    },
    "z-image": {
        "label": "Z-Image Turbo",
        "steps": {"low": 4, "medium": 8, "high": 12},
        "cfg": 1.0, "sampler": "res_multistep", "scheduler": "simple", "shift": 3.0,
    },
}  # fmt: skip

# Z-Image ha bisogno di encoder e VAE separati: si cercano per nome tra quelli installati.
Z_IMAGE_ENCODER = "qwen_3_4b"
Z_IMAGE_VAE = "ae"

# Qwen-Image 2.1 (Turbo): genera e modifica su istruzione («aggiungi la neve»), con l'immagine
# di partenza come riferimento. Workflow ricalcato dal template ufficiale di ComfyUI
# (image_qwen_image_2_1_turbo_image_edit): 8 passi, cfg 1, sigma fissi.
QWEN21_ENCODER = "qwen3vl_8b"  # qwen3vl_8b_int8_convrot / _bf16 / _w4a8
QWEN21_VAE = "qwen_image_2.1_vae_bf16"
QWEN21_SIGMAS = "1.0, 0.978453, 0.95418, 0.926626, 0.89508, 0.845148, 0.704534, 0.414568, 0"
EDIT_CAPABILITY = "image_edit"  # modifica su istruzione (non img2img)


# Wan 2.2 5B: video da testo o a partire da un'immagine. Workflow ricalcato dal template
# ufficiale di ComfyUI (video_wan2_2_5B_ti2v): 24 fotogrammi al secondo, uni_pc, shift 8.
VIDEO_CAPABILITY = "video_generation"
VIDEO_TIMEOUT_S = 1800
VIDEO_FPS = 24
# Il modello rende bene clip di circa 5 secondi: oltre, il video si fa a segmenti, ognuno a
# partire dall'ultimo fotogramma del precedente, e si unisce in un file solo.
SEGMENT_SECONDS = 5
# Rifinitura (qualità media e alta): Real-ESRGAN ingrandisce ogni fotogramma, poi si riporta a
# una volta e mezza il formato generato (720p → 1080p).
VIDEO_UPSCALER = "RealESRGAN_x2plus"
VIDEO_UPSCALE = 1.5
WAN_ENCODER = "umt5_xxl_fp8_e4m3fn_scaled"
WAN_VAE = "wan2.2_vae"
WAN_STEPS: dict[Quality, int] = {"low": 15, "medium": 20, "high": 30}
WAN_NEGATIVE = (
    "overexposed, static, blurry details, subtitles, painting, still frame, worst quality, "
    "low quality, jpeg artifacts, ugly, deformed, extra fingers, bad hands, bad face, "
    "fused fingers, cluttered background, walking backwards"
)


def is_video_model(name: str) -> bool:
    return "wan2.2_ti2v" in name.lower()


def video_output_size(req: ImageRequest, upscale: bool) -> tuple[int, int]:
    width, height = video_size(req)
    if not upscale:
        return width, height
    return int(width * VIDEO_UPSCALE), int(height * VIDEO_UPSCALE)


def _upscaled(req: ImageRequest, extras: dict[str, str]) -> bool:
    return "upscaler" in extras and req.quality != "low"


def video_size(req: ImageRequest) -> tuple[int, int]:
    """Il formato scelto portato alle dimensioni del modello (720p; 480p in qualità bassa)."""
    long, short = (832, 480) if req.quality == "low" else (1280, 704)
    if req.width > req.height:
        return long, short
    if req.height > req.width:
        return short, long
    side = 640 if req.quality == "low" else 960
    return side, side


def video_segments(seconds: int) -> list[int]:
    """Le durate dei segmenti: 12 secondi → 5, 5, 2."""
    full, rest = divmod(seconds, SEGMENT_SECONDS)
    return [SEGMENT_SECONDS] * full + ([rest] if rest else [])


def _add_upscale(
    workflow: dict[str, Any], key: str, frames: list[Any], size: tuple[int, int]
) -> list[Any]:
    """Ingrandisce i fotogrammi di un segmento (uno alla volta costa meno memoria)."""
    workflow[f"{key}17"] = {"class_type": "ImageUpscaleWithModel", "inputs": {
        "upscale_model": ["17", 0], "image": frames}}  # fmt: skip
    workflow[f"{key}18"] = {"class_type": "ImageScale", "inputs": {
        "image": [f"{key}17", 0], "upscale_method": "lanczos", "width": size[0],
        "height": size[1], "crop": "disabled"}}  # fmt: skip
    return [f"{key}18", 0]


def _add_segments(
    workflow: dict[str, Any],
    segments: list[int],
    seed: int,
    finish: Callable[[str, list[Any]], list[Any]],
) -> list[Any]:
    """I segmenti dopo il primo. Ognuno parte dall'ultimo fotogramma del precedente, prende i
    suoi colori (senza, a ogni stacco si vede un salto di tinta) e perde il primo fotogramma,
    che è già nel video. Restituisce il collegamento a tutti i fotogrammi in fila."""
    joined = finish("1", ["9", 0])
    previous: list[Any] = ["9", 0]
    for index, seconds in enumerate(segments[1:], 2):
        ids = {k: f"{index}{k}" for k in ("20", "07", "08", "09", "14", "15", "16")}
        workflow[ids["20"]] = {"class_type": "ImageFromBatch", "inputs": {
            "image": previous, "batch_index": -1, "length": 1}}  # fmt: skip
        workflow[ids["07"]] = {"class_type": "Wan22ImageToVideoLatent", "inputs": {
            **workflow["7"]["inputs"], "length": seconds * VIDEO_FPS + 1,
            "start_image": [ids["20"], 0]}}  # fmt: skip
        workflow[ids["08"]] = {"class_type": "KSampler", "inputs": {
            **workflow["8"]["inputs"], "latent_image": [ids["07"], 0],
            "seed": seed + index - 1}}  # fmt: skip
        workflow[ids["09"]] = {"class_type": "VAEDecodeTiled", "inputs": {
            **workflow["9"]["inputs"], "samples": [ids["08"], 0]}}  # fmt: skip
        workflow[ids["14"]] = {"class_type": "ColorTransfer", "inputs": {
            "image_target": [ids["09"], 0], "image_ref": [ids["20"], 0],
            "method": "reinhard_lab", "source_stats": "target_frame",
            "source_stats.target_index": 0, "strength": 1.0}}  # fmt: skip
        workflow[ids["15"]] = {"class_type": "ImageFromBatch", "inputs": {
            "image": [ids["14"], 0], "batch_index": 1, "length": seconds * VIDEO_FPS}}  # fmt: skip
        workflow[ids["16"]] = {"class_type": "ImageBatch", "inputs": {
            "image1": joined, "image2": finish(str(index), [ids["15"], 0])}}  # fmt: skip
        previous, joined = [ids["14"], 0], [ids["16"], 0]
    return joined


def build_video_workflow(
    model: str, req: ImageRequest, seed: int, extras: dict[str, str], source: str | None
) -> dict[str, Any]:
    width, height = video_size(req)
    segments = video_segments(req.seconds)
    latent: dict[str, Any] = {
        "vae": ["3", 0], "width": width, "height": height,
        "length": segments[0] * VIDEO_FPS + 1, "batch_size": 1,
    }  # fmt: skip
    workflow: dict[str, Any] = {
        "1": {"class_type": "UNETLoader",
              "inputs": {"unet_name": model, "weight_dtype": "default"}},
        "2": {"class_type": "CLIPLoader",
              "inputs": {"clip_name": extras["text_encoder"], "type": "wan"}},
        "3": {"class_type": "VAELoader", "inputs": {"vae_name": extras["vae"]}},
        "4": {"class_type": "ModelSamplingSD3", "inputs": {"model": ["1", 0], "shift": 8.0}},
        "5": {"class_type": "CLIPTextEncode", "inputs": {"text": req.prompt, "clip": ["2", 0]}},
        "6": {"class_type": "CLIPTextEncode", "inputs": {"text": WAN_NEGATIVE, "clip": ["2", 0]}},
        "7": {"class_type": "Wan22ImageToVideoLatent", "inputs": latent},
        "8": {"class_type": "KSampler", "inputs": {
            "model": ["4", 0], "positive": ["5", 0], "negative": ["6", 0],
            "latent_image": ["7", 0], "seed": seed, "steps": WAN_STEPS[req.quality], "cfg": 5.0,
            "sampler_name": "uni_pc", "scheduler": "simple", "denoise": 1.0}},
        # A tasselli: tutti i fotogrammi insieme non stanno in 16 GB.
        "9": {"class_type": "VAEDecodeTiled", "inputs": {
            "samples": ["8", 0], "vae": ["3", 0], "tile_size": 256, "overlap": 64,
            "temporal_size": 64, "temporal_overlap": 8}},
        "10": {"class_type": "CreateVideo", "inputs": {"images": ["9", 0], "fps": VIDEO_FPS}},
        "11": {"class_type": "SaveVideo", "inputs": {
            "video": ["10", 0], "filename_prefix": "aiorch/video", "format": "mp4",
            "format.codec": "h264"}},
    }  # fmt: skip
    if source:
        # L'immagine di partenza, ritagliata al formato del video, è il primo fotogramma.
        workflow["12"] = {"class_type": "LoadImage", "inputs": {"image": source}}
        workflow["13"] = {"class_type": "ImageScale", "inputs": {
            "image": ["12", 0], "upscale_method": "lanczos", "width": width,
            "height": height, "crop": "center"}}  # fmt: skip
        latent["start_image"] = ["13", 0]
    upscale = _upscaled(req, extras)
    if upscale:
        workflow["17"] = {"class_type": "UpscaleModelLoader",
                          "inputs": {"model_name": extras["upscaler"]}}  # fmt: skip

    def finish(key: str, frames: list[Any]) -> list[Any]:
        if not upscale:
            return frames
        return _add_upscale(workflow, key, frames, video_output_size(req, True))

    workflow["10"]["inputs"]["images"] = _add_segments(workflow, segments, seed, finish)
    return workflow


def template_for_checkpoint(name: str) -> str:
    lower = name.lower()
    if "flux" in lower:
        return "flux-schnell" if "schnell" in lower else "flux-dev"
    return "sdxl"


def _find(options: list[str], stem: str) -> str | None:
    return next((o for o in options if o.rsplit(".", 1)[0] == stem), None)


# Lato massimo dell'immagine da modificare: oltre, ComfyUI la riduce (circa 1 megapixel).
EDIT_MEGAPIXELS = 1.0
# Bordo della maschera allargato (pixel): il nuovo contenuto si raccorda con quello intorno.
MASK_GROW = 12


def _mask_nodes(mask_name: str, megapixels: float = EDIT_MEGAPIXELS) -> dict[str, Any]:
    """Maschera caricata e portata alla stessa scala dell'immagine (nodo «33» = MASK)."""
    return {
        "30": {"class_type": "LoadImage", "inputs": {"image": mask_name}},
        "31": {
            "class_type": "ImageScaleToTotalPixels",
            "inputs": {
                "image": ["30", 0],
                "upscale_method": "nearest-exact",
                "megapixels": megapixels,
                "resolution_steps": 64,
            },
        },
        "32": {"class_type": "ImageToMask", "inputs": {"image": ["31", 0], "channel": "red"}},
        "33": {
            "class_type": "GrowMask",
            "inputs": {"mask": ["32", 0], "expand": MASK_GROW, "tapered_corners": True},
        },
    }


def _composite(workflow: dict[str, Any], decoded: list[Any], save: str, n: int) -> None:
    """Il risultato incollato sull'originale solo dentro la maschera."""
    destination: list[Any] = ["21", 0]
    if n > 1:
        workflow["35"] = {
            "class_type": "RepeatImageBatch",
            "inputs": {"image": ["21", 0], "amount": n},
        }
        destination = ["35", 0]
    workflow["36"] = {
        "class_type": "ImageCompositeMasked",
        "inputs": {
            "destination": destination,
            "source": decoded,
            "x": 0,
            "y": 0,
            "resize_source": True,
            "mask": ["33", 0],
        },
    }
    workflow[save]["inputs"]["images"] = ["36", 0]


def _edit_latent(source_name: str, vae: list[Any], n: int) -> dict[str, Any]:
    """Nodi che trasformano l'immagine caricata nel latente di partenza (img2img)."""
    nodes: dict[str, Any] = {
        "20": {"class_type": "LoadImage", "inputs": {"image": source_name}},
        "21": {
            "class_type": "ImageScaleToTotalPixels",
            "inputs": {
                "image": ["20", 0],
                "upscale_method": "lanczos",
                "megapixels": EDIT_MEGAPIXELS,
                # Lati multipli di 64, come vogliono i modelli di diffusione
                # (le versioni vecchie di ComfyUI ignorano il campo).
                "resolution_steps": 64,
            },
        },
        "22": {"class_type": "VAEEncode", "inputs": {"pixels": ["21", 0], "vae": vae}},
    }
    if n > 1:
        nodes["23"] = {
            "class_type": "RepeatLatentBatch",
            "inputs": {"samples": ["22", 0], "amount": n},
        }
    return nodes


def build_workflow(
    model_id: str,
    template: str,
    req: ImageRequest,
    seed: int,
    extras: dict[str, str],
    source_name: str | None = None,
    mask_name: str | None = None,
) -> dict[str, Any]:
    """Workflow ComfyUI in formato API per il modello scelto. Con `source_name` (immagine già
    caricata in ComfyUI) si parte da quell'immagine: il «denoise» dice quanto cambiarla."""
    params = TEMPLATES[template]
    steps = params["steps"][req.quality]
    width, height = snap(req.width), snap(req.height)
    denoise = round(min(1.0, max(0.05, req.strength)), 2) if source_name else 1.0
    if source_name:
        # Con poca forza i passi effettivi sono pochi: se ne usano di più per non perdere qualità.
        steps = max(steps, round(steps / max(denoise, 0.2)))
    sampler = {
        "seed": seed,
        "steps": steps,
        "cfg": params["cfg"],
        "sampler_name": params["sampler"],
        "scheduler": params["scheduler"],
        "denoise": denoise,
    }
    if template == "z-image":
        workflow: dict[str, Any] = {
            "1": {
                "class_type": "UNETLoader",
                "inputs": {"unet_name": model_id, "weight_dtype": "default"},
            },
            "2": {
                "class_type": "CLIPLoader",
                "inputs": {
                    "clip_name": extras["text_encoder"],
                    "type": "lumina2",
                    "device": "default",
                },
            },
            "3": {"class_type": "VAELoader", "inputs": {"vae_name": extras["vae"]}},
            "4": {
                "class_type": "ModelSamplingAuraFlow",
                "inputs": {"model": ["1", 0], "shift": params["shift"]},
            },
            "5": {"class_type": "CLIPTextEncode", "inputs": {"clip": ["2", 0], "text": req.prompt}},
            "6": {"class_type": "ConditioningZeroOut", "inputs": {"conditioning": ["5", 0]}},
            "7": {
                "class_type": "EmptySD3LatentImage",
                "inputs": {"width": width, "height": height, "batch_size": req.n},
            },
            "8": {
                "class_type": "KSampler",
                "inputs": {
                    "model": ["4", 0],
                    "positive": ["5", 0],
                    "negative": ["6", 0],
                    "latent_image": ["7", 0],
                    **sampler,
                },
            },
            "9": {"class_type": "VAEDecode", "inputs": {"samples": ["8", 0], "vae": ["3", 0]}},
            "10": {
                "class_type": "SaveImage",
                "inputs": {"images": ["9", 0], "filename_prefix": "aiorch"},
            },
        }
        if source_name:
            workflow.update(_edit_latent(source_name, ["3", 0], req.n))
            del workflow["7"]
            workflow["8"]["inputs"]["latent_image"] = ["23" if req.n > 1 else "22", 0]
            if mask_name:
                _masked_latent(workflow, "8", mask_name, req.n)
                _composite(workflow, ["9", 0], "10", req.n)
        return workflow
    latent = "EmptySD3LatentImage" if template.startswith("flux") else "EmptyLatentImage"
    workflow = {
        "1": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": model_id}},
        "2": {"class_type": "CLIPTextEncode", "inputs": {"clip": ["1", 1], "text": req.prompt}},
        "3": {
            "class_type": "CLIPTextEncode",
            "inputs": {"clip": ["1", 1], "text": params["negative"]},
        },
        "4": {
            "class_type": latent,
            "inputs": {"width": width, "height": height, "batch_size": req.n},
        },
        "5": {
            "class_type": "KSampler",
            "inputs": {
                "model": ["1", 0],
                "positive": ["2", 0],
                "negative": ["3", 0],
                "latent_image": ["4", 0],
                **sampler,
            },
        },
        "6": {"class_type": "VAEDecode", "inputs": {"samples": ["5", 0], "vae": ["1", 2]}},
        "7": {
            "class_type": "SaveImage",
            "inputs": {"images": ["6", 0], "filename_prefix": "aiorch"},
        },
    }
    if source_name:
        workflow.update(_edit_latent(source_name, ["1", 2], req.n))
        del workflow["4"]
        workflow["5"]["inputs"]["latent_image"] = ["23" if req.n > 1 else "22", 0]
        if mask_name:
            _masked_latent(workflow, "5", mask_name, req.n)
            _composite(workflow, ["6", 0], "7", req.n)
    return workflow


def _masked_latent(workflow: dict[str, Any], sampler: str, mask_name: str, n: int) -> None:
    """Il campionatore ridisegna solo la zona della maschera."""
    workflow.update(_mask_nodes(mask_name))
    workflow["34"] = {
        "class_type": "SetLatentNoiseMask",
        "inputs": {"samples": ["23" if n > 1 else "22", 0], "mask": ["33", 0]},
    }
    workflow[sampler]["inputs"]["latent_image"] = ["34", 0]


def build_qwen21_workflow(
    model_id: str,
    req: ImageRequest,
    seed: int,
    extras: dict[str, str],
    source_name: str | None = None,
    mask_name: str | None = None,
) -> dict[str, Any]:
    """Qwen-Image 2.1 Turbo: genera dal testo o modifica l'immagine seguendo l'istruzione.
    Con la maschera il risultato si incolla sull'originale solo in quella zona."""
    workflow: dict[str, Any] = {
        "1": {
            "class_type": "UNETLoader",
            "inputs": {"unet_name": model_id, "weight_dtype": "default"},
        },
        "2": {
            "class_type": "CLIPLoader",
            "inputs": {
                "clip_name": extras["text_encoder"],
                "type": "qwen_image",
                "device": "default",
            },
        },
        "3": {"class_type": "VAELoader", "inputs": {"vae_name": extras["vae"]}},
        "4": {
            "class_type": "QwenImage21Cache",
            "inputs": {"model": ["1", 0], "device": "auto", "dtype": "default"},
        },
        "5": {
            "class_type": "TextEncodeQwenImage21",
            "inputs": {
                "clip": ["2", 0],
                "prompt": req.prompt,
                "negative_prompt": "",
                # 0 = la tela segue l'immagine di riferimento (modifica)
                "resolution": 0 if source_name else 1024,
                "vae": ["3", 0],
            },
        },
        "7": {
            "class_type": "CFGGuider",
            "inputs": {"model": ["4", 0], "positive": ["5", 0], "negative": ["5", 1], "cfg": 1.0},
        },
        "8": {"class_type": "KSamplerSelect", "inputs": {"sampler_name": "euler"}},
        "9": {"class_type": "ManualSigmas", "inputs": {"sigmas": QWEN21_SIGMAS}},
        "10": {"class_type": "RandomNoise", "inputs": {"noise_seed": seed}},
        "11": {
            "class_type": "SamplerCustomAdvanced",
            "inputs": {
                "noise": ["10", 0],
                "guider": ["7", 0],
                "sampler": ["8", 0],
                "sigmas": ["9", 0],
                "latent_image": ["6", 0],
            },
        },
        "12": {"class_type": "VAEDecode", "inputs": {"samples": ["11", 0], "vae": ["3", 0]}},
        "13": {
            "class_type": "SaveImage",
            "inputs": {"images": ["12", 0], "filename_prefix": "aiorch"},
        },
    }
    if source_name:
        megapixels = {"low": 0.6, "medium": 1.0, "high": 1.6}[req.quality]
        workflow["20"] = {"class_type": "LoadImage", "inputs": {"image": source_name}}
        workflow["21"] = {
            "class_type": "ImageScaleToTotalPixels",
            "inputs": {
                "image": ["20", 0],
                "upscale_method": "lanczos",
                "megapixels": megapixels,
                "resolution_steps": 64,
            },
        }
        workflow["5"]["inputs"]["images.image_1"] = ["21", 0]
        latent: list[Any] = ["5", 2]
        if req.n > 1:
            workflow["6"] = {
                "class_type": "RepeatLatentBatch",
                "inputs": {"samples": ["5", 2], "amount": req.n},
            }
            latent = ["6", 0]
        workflow["11"]["inputs"]["latent_image"] = latent
        if mask_name:
            workflow.update(_mask_nodes(mask_name, megapixels))
            _composite(workflow, ["12", 0], "13", req.n)
    else:
        workflow["6"] = {
            "class_type": "EmptyLatentImage",
            "inputs": {"width": snap(req.width), "height": snap(req.height), "batch_size": req.n},
        }
    return workflow


def _sampler_node(workflow: dict[str, Any]) -> str | None:
    return next((k for k, v in workflow.items() if v["class_type"] == "KSampler"), None)


def is_qwen21(name: str) -> bool:
    lower = name.lower()
    return "qwen_image_2.1" in lower and "turbo" in lower and lower.endswith(".safetensors")


def _node_errors(body: dict[str, Any]) -> str:
    error = body.get("error") or {}
    parts = [str(error.get("message") or "")]
    for node in (body.get("node_errors") or {}).values():
        for e in node.get("errors", []):
            parts.append(
                f"{node.get('class_type')}: {e.get('message')} {e.get('details', '')}".strip()
            )
    return "; ".join(p for p in parts if p)[:400] or "richiesta rifiutata"


def _details(
    template: str, workflow: dict[str, Any], req: ImageRequest, seed: int, masked: bool
) -> dict[str, Any]:
    """Riga sotto le immagini: famiglia, passi, forza o istruzione, maschera."""
    if template == "qwen-image-2.1":
        base: dict[str, Any] = {
            "quality": req.quality,
            "seed": seed,
            "family": "Qwen-Image 2.1 Turbo",
            "steps": 8,
        }
        if req.editing:
            return base | {"edit": True, "instruct": True, "masked": masked}
        return base | {"width": snap(req.width), "height": snap(req.height)}
    sampler = workflow[_sampler_node(workflow) or ""]["inputs"]
    base = {
        "quality": req.quality,
        "seed": seed,
        "family": TEMPLATES[template]["label"],
        "steps": sampler["steps"],
    }
    if req.editing:
        return base | {"edit": True, "strength": sampler["denoise"], "masked": masked}
    return base | {"width": snap(req.width), "height": snap(req.height)}


class ComfyUIProvider:
    """Server ComfyUI: genera immagini con i modelli installati, senza dati in uscita."""

    name = "ComfyUI"
    cloud = False

    def __init__(self, base_url: str, client: httpx.AsyncClient | None = None) -> None:
        self.base_url = base_url.rstrip("/")
        self._client = client or httpx.AsyncClient(
            base_url=self.base_url, timeout=httpx.Timeout(15.0, read=60.0)
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def list_models(self) -> list[ModelInfo]:
        return []

    async def _folder(self, folder: str) -> list[str]:
        try:
            response = await self._client.get(f"/models/{folder}")
            response.raise_for_status()
        except httpx.HTTPError as exc:
            raise ProviderError(f"ComfyUI non raggiungibile su {self.base_url}: {exc}") from exc
        return [str(x) for x in response.json()]

    async def _qwen21_extras(self) -> dict[str, str]:
        encoders, vaes = await self._folder("text_encoders"), await self._folder("vae")
        encoder = next(
            (
                e
                for stem in ("int8_convrot", "w4a8", "bf16")
                for e in encoders
                if e == f"{QWEN21_ENCODER}_{stem}.safetensors"
            ),
            None,
        )
        extras = {}
        if encoder:
            extras["text_encoder"] = encoder
        if vae := _find(vaes, QWEN21_VAE):
            extras["vae"] = vae
        return extras

    async def _wan_extras(self) -> dict[str, str]:
        encoders, vaes = await self._folder("text_encoders"), await self._folder("vae")
        extras = {}
        if encoder := _find(encoders, WAN_ENCODER):
            extras["text_encoder"] = encoder
        if vae := _find(vaes, WAN_VAE):
            extras["vae"] = vae
        if upscaler := _find(await self._folder("upscale_models"), VIDEO_UPSCALER):
            extras["upscaler"] = upscaler
        return extras

    async def _extras(self) -> dict[str, str]:
        encoders, vaes = await self._folder("text_encoders"), await self._folder("vae")
        extras = {}
        if encoder := _find(encoders, Z_IMAGE_ENCODER):
            extras["text_encoder"] = encoder
        if vae := _find(vaes, Z_IMAGE_VAE):
            extras["vae"] = vae
        return extras

    async def discover(self) -> list[RemoteModel]:
        """Checkpoint (SDXL, Flux) e modelli di diffusione supportati (Z-Image, se ci sono
        encoder e VAE). Gli altri richiedono workflow o nodi che qui non gestiamo."""
        found = [
            RemoteModel(name, [IMAGE_CAPABILITY],
                        description=TEMPLATES[template_for_checkpoint(name)]["label"])
            for name in await self._folder("checkpoints")
        ]  # fmt: skip
        extras = await self._extras()
        qwen = None
        for name in await self._folder("diffusion_models"):
            if is_video_model(name):
                if {"text_encoder", "vae"} <= (await self._wan_extras()).keys():
                    # Sta nella modalità Immagine: la capability video dice cosa produce.
                    found.append(
                        RemoteModel(
                            name,
                            [IMAGE_CAPABILITY, VIDEO_CAPABILITY],
                            description="Wan 2.2 · video",
                        )
                    )
            elif "z_image" in name.lower() and {"text_encoder", "vae"} <= extras.keys():
                found.append(RemoteModel(name, [IMAGE_CAPABILITY], description="Z-Image Turbo"))
            elif is_qwen21(name):
                qwen = qwen if qwen is not None else await self._qwen21_extras()
                if {"text_encoder", "vae"} <= qwen.keys():
                    found.append(
                        RemoteModel(
                            name,
                            [IMAGE_CAPABILITY, EDIT_CAPABILITY],
                            description="Qwen-Image 2.1 Turbo · modifica su istruzione",
                        )
                    )
        return sorted(found, key=lambda m: m.id)

    async def generate_images(self, model: str, req: ImageRequest) -> ImageResult:
        if is_video_model(model):
            return await self._generate_video(model, req)
        checkpoints = await self._folder("checkpoints")
        if model in checkpoints:
            template, extras = template_for_checkpoint(model), {}
        elif "z_image" in model.lower():
            template, extras = "z-image", await self._extras()
            if {"text_encoder", "vae"} - extras.keys():
                raise ProviderError("Z-Image: mancano l'encoder qwen_3_4b o il VAE ae in ComfyUI")
        elif is_qwen21(model):
            template, extras = "qwen-image-2.1", await self._qwen21_extras()
            if {"text_encoder", "vae"} - extras.keys():
                raise ProviderError(
                    "Qwen-Image 2.1: in ComfyUI mancano l'encoder qwen3vl_8b o il VAE"
                )
        else:
            raise ProviderError(f"ComfyUI: modello «{model}» non installato o non supportato")
        seed = req.seed if req.seed is not None else random.randint(0, 2**31 - 1)
        source_name = (
            await self._upload(req.source or b"", req.source_mime) if req.editing else None
        )
        mask_name = await self._upload(req.mask, "image/png") if req.editing and req.mask else None
        if template == "qwen-image-2.1":
            workflow = build_qwen21_workflow(model, req, seed, extras, source_name, mask_name)
        else:
            workflow = build_workflow(model, template, req, seed, extras, source_name, mask_name)
        start = time.perf_counter()
        images = await self._execute(workflow, TIMEOUT_S)
        return ImageResult(
            images,
            int((time.perf_counter() - start) * 1000),
            _details(template, workflow, req, seed, mask_name is not None),
        )

    async def _generate_video(self, model: str, req: ImageRequest) -> ImageResult:
        extras = await self._wan_extras()
        if {"text_encoder", "vae"} - extras.keys():
            raise ProviderError(f"Wan 2.2: in ComfyUI mancano {WAN_ENCODER} o {WAN_VAE}")
        seed = req.seed if req.seed is not None else random.randint(0, 2**31 - 1)
        source = await self._upload(req.source, req.source_mime) if req.source else None
        workflow = build_video_workflow(model, req, seed, extras, source)
        start = time.perf_counter()
        segments = len(video_segments(req.seconds))
        videos = await self._execute(workflow, VIDEO_TIMEOUT_S * segments)
        width, height = video_output_size(req, _upscaled(req, extras))
        return ImageResult(
            videos,
            int((time.perf_counter() - start) * 1000),
            {
                "quality": req.quality,
                "seed": seed,
                "family": "Wan 2.2",
                "steps": WAN_STEPS[req.quality],
                "width": width,
                "height": height,
                "video": True,
                "seconds": req.seconds,
                "segments": segments,
                "upscaled": _upscaled(req, extras),
            },  # fmt: skip
        )

    async def _execute(self, workflow: dict[str, Any], limit_s: int) -> list[GeneratedImage]:
        """Mette in coda il workflow, aspetta e scarica i file prodotti."""
        try:
            response = await self._client.post(
                "/prompt", json={"prompt": workflow, "client_id": str(uuid.uuid4())}
            )
        except httpx.HTTPError as exc:
            raise ProviderError(f"ComfyUI non raggiungibile: {exc}") from exc
        if response.status_code >= 400:
            raise ProviderError(f"ComfyUI: {_node_errors(response.json())}")
        prompt_id = response.json()["prompt_id"]
        try:
            async with asyncio.timeout(limit_s):
                entry = await self._wait(prompt_id)
        except TimeoutError as exc:
            await self._cancel(prompt_id)
            raise ProviderError(f"ComfyUI: nessun risultato entro {limit_s}s") from exc
        except asyncio.CancelledError:
            # Stop dall'interfaccia: si toglie il lavoro dalla coda di ComfyUI.
            await asyncio.shield(self._cancel(prompt_id))
            raise
        status = entry.get("status") or {}
        if status.get("status_str") == "error":
            messages = [m[1].get("exception_message", "") for m in status.get("messages", [])
                        if m and m[0] == "execution_error"]  # fmt: skip
            raise ProviderError(f"ComfyUI: {'; '.join(messages)[:400] or 'errore di esecuzione'}")
        images = []
        for output in (entry.get("outputs") or {}).values():
            for img in output.get("images", []):
                view = await self._client.get("/view", params={
                    "filename": img["filename"], "subfolder": img.get("subfolder", ""),
                    "type": img.get("type", "output"),
                })  # fmt: skip
                view.raise_for_status()
                images.append(
                    GeneratedImage(view.content, view.headers.get("content-type", "image/png"))
                )
        if not images:
            raise ProviderError("ComfyUI non ha restituito immagini")
        return images

    async def _upload(self, data: bytes, mime: str) -> str:
        """Carica in ComfyUI un'immagine (da modificare o maschera); il nome per LoadImage."""
        extension = "jpg" if "jpeg" in mime else "png"
        try:
            response = await self._client.post(
                "/upload/image",
                files={"image": (f"aiorch-{uuid.uuid4().hex}.{extension}", data, mime)},
                data={"overwrite": "true", "type": "input"},
            )  # fmt: skip
        except httpx.HTTPError as exc:
            raise ProviderError(f"ComfyUI non raggiungibile: {exc}") from exc
        if response.status_code >= 400:
            raise ProviderError(f"ComfyUI non ha accettato l'immagine: {response.text[:200]}")
        body = response.json()
        return f"{body['subfolder']}/{body['name']}" if body.get("subfolder") else body["name"]

    async def _wait(self, prompt_id: str) -> dict[str, Any]:
        while True:
            response = await self._client.get(f"/history/{prompt_id}")
            response.raise_for_status()
            entry = response.json().get(prompt_id)
            if entry and (entry.get("status") or {}).get("completed") is not None:
                return entry
            await asyncio.sleep(0.5)

    async def _cancel(self, prompt_id: str) -> None:
        try:
            await self._client.post("/queue", json={"delete": [prompt_id]})
            await self._client.post("/interrupt", json={"prompt_id": prompt_id})
        except httpx.HTTPError:
            pass

    async def chat_stream(self, *args: Any, **kwargs: Any):  # noqa: ANN201
        raise ProviderError("ComfyUI genera solo immagini: attiva la modalità Immagine")
        yield  # pragma: no cover


# --- API immagini compatibile OpenAI ---------------------------------------------------------


async def openai_generate_images(
    client: httpx.AsyncClient, name: str, model: str, req: ImageRequest
) -> ImageResult:
    """POST /images/generations (OpenAI gpt-image, Gemini/Imagen via endpoint compatibile);
    con un'immagine di partenza POST /images/edits (multipart)."""
    if req.editing:
        return await _openai_edit(client, name, model, req)
    payload = {
        "model": model,
        "prompt": req.prompt,
        "size": f"{req.width}x{req.height}",
        "quality": req.quality,
        "n": req.n,
    }
    start = time.perf_counter()
    try:
        response = await client.post("images/generations", json=payload, timeout=TIMEOUT_S)
    except httpx.HTTPError as exc:
        raise ProviderError(f"{name} non raggiungibile: {exc}") from exc
    if response.status_code >= 400:
        try:
            body = response.json()
            error = body.get("error", body) if isinstance(body, dict) else body
            detail = error.get("message") if isinstance(error, dict) else str(error)
        except ValueError:
            detail = response.text[:300]
        raise ProviderError(f"{name} {response.status_code}: {detail}")
    images = []
    for item in response.json().get("data", []):
        if b64 := item.get("b64_json"):
            images.append(GeneratedImage(base64.b64decode(b64)))
        elif url := item.get("url"):
            fetched = await client.get(url)
            fetched.raise_for_status()
            images.append(
                GeneratedImage(fetched.content, fetched.headers.get("content-type", "image/png"))
            )
    if not images:
        raise ProviderError(f"{name} non ha restituito immagini")
    return ImageResult(
        images,
        int((time.perf_counter() - start) * 1000),
        {"width": req.width, "height": req.height, "quality": req.quality},
    )


async def _openai_edit(
    client: httpx.AsyncClient, name: str, model: str, req: ImageRequest
) -> ImageResult:
    extension = "jpg" if "jpeg" in req.source_mime else "png"
    start = time.perf_counter()
    try:
        response = await client.post(
            "images/edits",
            files={"image": (f"source.{extension}", req.source or b"", req.source_mime)},
            data={"model": model, "prompt": req.prompt, "n": str(req.n), "quality": req.quality},
            timeout=TIMEOUT_S,
        )
    except httpx.HTTPError as exc:
        raise ProviderError(f"{name} non raggiungibile: {exc}") from exc
    if response.status_code >= 400:
        try:
            body = response.json()
            error = body.get("error", body) if isinstance(body, dict) else body
            detail = error.get("message") if isinstance(error, dict) else str(error)
        except ValueError:
            detail = response.text[:300]
        raise ProviderError(f"{name} non modifica immagini ({response.status_code}): {detail}")
    images = [GeneratedImage(base64.b64decode(item["b64_json"]))
              for item in response.json().get("data", []) if item.get("b64_json")]  # fmt: skip
    if not images:
        raise ProviderError(f"{name} non ha restituito immagini")
    return ImageResult(images, int((time.perf_counter() - start) * 1000),
                       {"quality": req.quality, "edit": True})  # fmt: skip
