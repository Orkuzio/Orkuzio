"""Voce → testo in locale con faster-whisper: l'audio non esce dalla macchina, quindi va bene
anche nei workspace solo locali. Il modello si carica alla prima richiesta e resta in memoria;
le trascrizioni passano una alla volta (il modello usa già tutti i core)."""

import asyncio
import io
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.config import get_settings

MAX_AUDIO_MB = 25
MAX_SECONDS = 600  # oltre 10 minuti si rifiuta: per la chat basta e avanza


class TranscriptionError(Exception):
    pass


@dataclass(frozen=True)
class Transcript:
    text: str
    language: str
    duration_s: float


_model: Any = None
_load_lock = threading.Lock()
_run_lock = asyncio.Lock()


def model_dir() -> Path:
    return Path(get_settings().data_dir) / "whisper"


def ensure_model() -> Path:
    """Scarica il modello in <data_dir>/whisper se non c'è (lo chiama l'app desktop all'avvio,
    sul computer dove gira). Il backend non scarica mai da solo durante una trascrizione."""
    from faster_whisper.utils import download_model

    name = get_settings().whisper_model
    try:
        return Path(download_model(name, cache_dir=str(model_dir()), local_files_only=True))
    except Exception:  # non c'è ancora: si scarica
        return Path(download_model(name, cache_dir=str(model_dir())))


def _load() -> Any:
    global _model
    with _load_lock:
        if _model is None:
            from faster_whisper import WhisperModel

            settings = get_settings()
            try:
                _model = WhisperModel(
                    settings.whisper_model, device="cpu", compute_type="int8",
                    download_root=str(model_dir()), local_files_only=True,
                )  # fmt: skip
            except Exception as exc:  # modello non scaricato o rovinato
                raise TranscriptionError(
                    f"Modello Whisper «{settings.whisper_model}» non disponibile in "
                    f"{model_dir()}: {exc}"
                ) from exc
        return _model


def decode(data: bytes) -> Any:
    """Audio qualsiasi (webm/opus del browser, wav, mp3…) → float32 mono a 16 kHz. La decodifica
    di faster-whisper usa un argomento che le versioni recenti di PyAV non hanno più."""
    import av
    import numpy as np

    resampler = av.AudioResampler(format="s16", layout="mono", rate=16000)
    chunks = []
    with av.open(io.BytesIO(data), mode="r") as container:
        for frame in container.decode(audio=0):
            for out in resampler.resample(frame):
                chunks.append(out.to_ndarray().reshape(-1))
        for out in resampler.resample(None):
            chunks.append(out.to_ndarray().reshape(-1))
    if not chunks:
        return np.zeros(0, dtype=np.float32)
    return np.concatenate(chunks).astype(np.float32) / 32768.0


def _transcribe(data: bytes, language: str | None) -> Transcript:
    model = _load()
    try:
        audio = decode(data)
        if len(audio) > MAX_SECONDS * 16000:
            raise TranscriptionError(f"Audio troppo lungo: massimo {MAX_SECONDS // 60} minuti")
        segments, info = model.transcribe(audio, language=language, vad_filter=True, beam_size=5)
        text = " ".join(s.text.strip() for s in segments).strip()
    except TranscriptionError:
        raise
    except Exception as exc:  # formato non leggibile da PyAV
        raise TranscriptionError(f"Audio non leggibile: {exc}") from exc
    return Transcript(text, info.language, round(info.duration, 1))


async def transcribe(data: bytes, language: str | None = None) -> Transcript:
    if not data:
        raise TranscriptionError("Audio vuoto")
    if len(data) > MAX_AUDIO_MB * 1024 * 1024:
        raise TranscriptionError(f"Audio troppo grande: massimo {MAX_AUDIO_MB} MB")
    async with _run_lock:
        return await asyncio.to_thread(_transcribe, data, language)


if __name__ == "__main__":
    # python -m app.services.transcription: prepara il modello della dettatura.
    print(ensure_model())
