"""Allegati: salvataggio su disco, riconoscimento del tipo, estrazione del testo e costruzione
del messaggio per il modello."""

import base64
import hashlib
import io
import mimetypes
import uuid
from pathlib import Path

from pypdf import PdfReader
from pypdf.errors import PdfReadError

from app.config import get_settings
from app.db.models import Attachment
from app.llm.base import ImagePart

IMAGE_MIMES = {"image/png", "image/jpeg", "image/gif", "image/webp"}
VIDEO_MIMES = {"video/mp4", "video/webm"}
# Una clip supera facilmente il limite pensato per documenti e immagini.
MAX_VIDEO_MB = 200
# Il testo di un allegato entra nel contesto del modello: oltre questa soglia si tronca.
MAX_TEXT_CHARS = 60_000


class AttachmentError(ValueError):
    pass


def storage_dir() -> Path:
    path = Path(get_settings().data_dir).expanduser() / "attachments"
    path.mkdir(parents=True, exist_ok=True)
    return path


def file_path(attachment: Attachment) -> Path:
    return storage_dir() / str(attachment.id)


def _decode_text(data: bytes) -> str | None:
    if b"\0" in data[:8192]:
        return None
    for encoding in ("utf-8", "utf-16"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return None


def _pdf_text(data: bytes) -> str:
    try:
        reader = PdfReader(io.BytesIO(data))
        pages = [page.extract_text() or "" for page in reader.pages]
    except (PdfReadError, ValueError, KeyError) as exc:
        raise AttachmentError(f"PDF non leggibile: {exc}") from exc
    text = "\n\n".join(f"[pagina {i}]\n{p.strip()}" for i, p in enumerate(pages, 1) if p.strip())
    if not text:
        raise AttachmentError("Il PDF non contiene testo estraibile (forse è una scansione)")
    return text


def classify(filename: str, declared_mime: str | None, data: bytes) -> tuple[str, str, str | None]:
    """(kind, mime, testo estratto). Solleva AttachmentError per i tipi non gestiti."""
    guessed = mimetypes.guess_type(filename)[0]
    mime = (declared_mime or guessed or "application/octet-stream").split(";")[0].strip()
    if mime in IMAGE_MIMES or (guessed in IMAGE_MIMES and mime == "application/octet-stream"):
        return "image", mime if mime in IMAGE_MIMES else str(guessed), None
    if mime in VIDEO_MIMES:
        return "video", mime, None
    if mime == "application/pdf" or filename.lower().endswith(".pdf"):
        return "pdf", "application/pdf", _pdf_text(data)
    text = _decode_text(data)
    if text is not None:
        return "text", mime if mime.startswith("text/") else "text/plain", text
    raise AttachmentError(
        f"Tipo di file non supportato ({mime}): si possono allegare immagini, PDF e file di testo"
    )


def create_attachment(filename: str, declared_mime: str | None, data: bytes) -> Attachment:
    video = (declared_mime or "") in VIDEO_MIMES
    max_mb = MAX_VIDEO_MB if video else get_settings().max_attachment_mb
    if len(data) > max_mb * 1024 * 1024:
        raise AttachmentError(f"File troppo grande (massimo {max_mb} MB)")
    if not data:
        raise AttachmentError("File vuoto")
    kind, mime, text = classify(filename, declared_mime, data)
    attachment = Attachment(
        id=uuid.uuid4(),
        filename=Path(filename).name[:255] or "allegato",
        mime=mime,
        kind=kind,
        size=len(data),
        sha256=hashlib.sha256(data).hexdigest(),
        extracted_text=text,
    )
    file_path(attachment).write_bytes(data)
    return attachment


def image_part(attachment: Attachment) -> ImagePart:
    data = file_path(attachment).read_bytes()
    return ImagePart(mime=attachment.mime, data_b64=base64.b64encode(data).decode())


def compose_user_content(content: str, attachments: list[Attachment]) -> str:
    """Il testo dei file allegati va in coda al messaggio, ciascuno col proprio nome.
    Le etichette sono in inglese e neutre: un'etichetta in italiano faceva credere al modello
    che l'utente scrivesse in italiano (vedi LANGUAGE_RULE in services/chat/prompts.py)."""
    blocks = [content]
    for a in attachments:
        if a.kind in ("image", "video"):
            continue
        text = a.extracted_text or ""
        if len(text) > MAX_TEXT_CHARS:
            text = text[:MAX_TEXT_CHARS] + "\n[… truncated]"
        blocks.append(f"[Attached file: {a.filename}]\n```\n{text}\n```")
    return "\n\n".join(blocks)
