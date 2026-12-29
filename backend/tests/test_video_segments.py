from app.llm.images import ImageRequest, build_video_workflow, video_segments

EXTRAS = {"text_encoder": "umt5", "vae": "wan"}


def _workflow(seconds: int) -> dict:
    req = ImageRequest(prompt="un cane che corre", seconds=seconds)
    return build_video_workflow("wan2.2_ti2v_5B", req, 7, EXTRAS, None)


def test_long_videos_are_made_of_five_second_segments() -> None:
    assert video_segments(3) == [3] and video_segments(12) == [5, 5, 2]
    short = _workflow(5)
    assert short["10"]["inputs"]["images"] == ["9", 0] and "216" not in short


def test_each_segment_starts_from_the_last_frame_of_the_previous_one() -> None:
    wf = _workflow(15)
    assert wf["220"]["inputs"] == {"image": ["9", 0], "batch_index": -1, "length": 1}
    assert wf["207"]["inputs"]["start_image"] == ["220", 0]
    assert wf["320"]["inputs"]["image"] == ["214", 0]  # il fotogramma già con i colori corretti
    assert [wf[n]["inputs"]["seed"] for n in ("8", "208", "308")] == [7, 8, 9]
    # Il primo fotogramma di ogni segmento è già nel video: in tutto 15 s × 24 + 1.
    frames = wf["7"]["inputs"]["length"] + wf["215"]["inputs"]["length"] * 1
    assert frames + wf["315"]["inputs"]["length"] == 15 * 24 + 1
    assert wf["10"]["inputs"]["images"] == ["316", 0]


def test_upscale_is_per_segment_and_skipped_for_drafts() -> None:
    extras = {**EXTRAS, "upscaler": "RealESRGAN_x2plus.pth"}
    req = ImageRequest(prompt="x", seconds=10, width=1280, height=704)
    wf = build_video_workflow("wan2.2_ti2v_5B", req, 7, extras, None)
    assert wf["216"]["inputs"] == {"image1": ["118", 0], "image2": ["218", 0]}
    assert (wf["118"]["inputs"]["width"], wf["118"]["inputs"]["height"]) == (1920, 1056)
    # Il segmento successivo riparte dal fotogramma non ingrandito.
    assert wf["220"]["inputs"]["image"] == ["9", 0]
    draft = ImageRequest(prompt="x", seconds=10, quality="low")
    assert "17" not in build_video_workflow("wan2.2_ti2v_5B", draft, 7, extras, None)
