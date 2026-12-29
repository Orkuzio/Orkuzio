"""Voce in chat: trascrizione locale (Whisper), il testo torna nella casella del messaggio."""

import httpx
import pytest

from app.services import transcription


async def test_the_transcription_comes_back_as_text(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: dict[str, object] = {}

    def fake(data: bytes, language: str | None) -> transcription.Transcript:
        seen.update(data=data, language=language)
        return transcription.Transcript("Che colore è il cielo?", "it", 2.4)

    monkeypatch.setattr(transcription, "_transcribe", fake)
    files = {"file": ("voce.webm", b"audio", "audio/webm")}
    response = await client.post("/audio/transcriptions", files=files, data={"language": "it"})
    assert response.status_code == 200
    assert response.json() == {
        "text": "Che colore è il cielo?",
        "language": "it",
        "duration_s": 2.4,
    }
    assert seen == {"data": b"audio", "language": "it"}


async def test_empty_or_unreadable_audio_is_refused(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    empty = await client.post(
        "/audio/transcriptions", files={"file": ("v.webm", b"", "audio/webm")}
    )
    assert empty.status_code == 422 and empty.json()["detail"] == "Audio vuoto"

    def broken(data: bytes, language: str | None) -> transcription.Transcript:
        raise transcription.TranscriptionError("Audio non leggibile: formato sconosciuto")

    monkeypatch.setattr(transcription, "_transcribe", broken)
    bad = await client.post("/audio/transcriptions", files={"file": ("v.webm", b"x", "audio/webm")})
    assert bad.status_code == 422 and bad.json()["detail"].startswith("Audio non leggibile")


def test_any_audio_is_decoded_to_16_khz_mono() -> None:
    import io
    import wave

    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(44100)
        w.writeframes(b"\0\0\0\0" * 44100)  # un secondo di silenzio stereo
    audio = transcription.decode(buf.getvalue())
    assert audio.dtype.name == "float32" and abs(len(audio) - 16000) < 200


def test_the_model_is_downloaded_only_when_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    from faster_whisper import utils

    calls: list[bool] = []
    present = {"yes": False}

    def fake(name: str, cache_dir: str, local_files_only: bool = False) -> str:
        calls.append(local_files_only)
        if local_files_only and not present["yes"]:
            raise FileNotFoundError(name)
        present["yes"] = True
        return f"{cache_dir}/{name}"

    monkeypatch.setattr(utils, "download_model", fake)
    first = transcription.ensure_model()
    assert calls == [True, False] and first.name == "small"  # mancava: scaricato
    calls.clear()
    transcription.ensure_model()
    assert calls == [True]  # c'è già: nessun download
