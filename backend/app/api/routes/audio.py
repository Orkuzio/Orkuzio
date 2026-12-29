from fastapi import APIRouter, Form, HTTPException, UploadFile, status

from app.services import transcription

router = APIRouter(prefix="/audio", tags=["audio"])


@router.post("/transcriptions")
async def transcribe(file: UploadFile, language: str | None = Form(None)) -> dict[str, object]:
    """Trascrive in locale (Whisper) un audio registrato nella chat; il testo torna nella casella
    del messaggio, da rileggere prima di inviarlo."""
    try:
        result = await transcription.transcribe(await file.read(), language or None)
    except transcription.TranscriptionError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
    return {"text": result.text, "language": result.language, "duration_s": result.duration_s}
