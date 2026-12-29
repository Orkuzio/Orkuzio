"""Video con Wan 2.2: workflow per ComfyUI e riconoscimento del file prodotto."""

from app.llm.images import VIDEO_FPS, ImageRequest, build_video_workflow, video_size
from app.services.attachments import classify, compose_user_content, create_attachment

MODEL = "wan2.2_ti2v_5B_fp16.safetensors"
EXTRAS = {"text_encoder": "umt5.safetensors", "vae": "wan2.2_vae.safetensors"}


def test_the_size_follows_format_and_quality() -> None:
    assert video_size(ImageRequest(prompt="x", width=1344, height=768)) == (1280, 704)
    assert video_size(ImageRequest(prompt="x", width=768, height=1344)) == (704, 1280)
    assert video_size(ImageRequest(prompt="x", width=1344, height=768, quality="low")) == (832, 480)


def test_the_workflow_lasts_the_requested_seconds() -> None:
    workflow = build_video_workflow(MODEL, ImageRequest(prompt="x", seconds=3), 1, EXTRAS, None)
    assert workflow["7"]["inputs"]["length"] == 3 * VIDEO_FPS + 1
    assert "start_image" not in workflow["7"]["inputs"]


def test_a_source_image_becomes_the_first_frame() -> None:
    workflow = build_video_workflow(MODEL, ImageRequest(prompt="x"), 1, EXTRAS, "foto.png")
    assert workflow["12"]["inputs"]["image"] == "foto.png"
    assert workflow["7"]["inputs"]["start_image"] == ["13", 0]


def test_a_video_is_not_read_as_text() -> None:
    assert classify("video-1.mp4", "video/mp4", b"\0\0\0 ftyp")[0] == "video"
    attachment = create_attachment("video-1.mp4", "video/mp4", b"\0\0\0 ftyp")
    assert compose_user_content("ciao", [attachment]) == "ciao"
