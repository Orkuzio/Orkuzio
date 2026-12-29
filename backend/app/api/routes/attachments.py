import asyncio
import uuid

from fastapi import APIRouter, HTTPException, UploadFile, status
from fastapi.responses import FileResponse

from app.api.deps import SessionDep
from app.api.schemas import AttachmentOut
from app.db.models import Attachment
from app.services.attachments import AttachmentError, create_attachment, file_path

router = APIRouter(prefix="/attachments", tags=["attachments"])


@router.post("", response_model=AttachmentOut, status_code=status.HTTP_201_CREATED)
async def upload(session: SessionDep, file: UploadFile) -> Attachment:
    data = await file.read()
    try:
        attachment = await asyncio.to_thread(
            create_attachment, file.filename or "allegato", file.content_type, data
        )
    except AttachmentError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
    session.add(attachment)
    await session.commit()
    return attachment


@router.get("/{attachment_id}", response_model=AttachmentOut)
async def metadata(session: SessionDep, attachment_id: uuid.UUID) -> Attachment:
    attachment = await session.get(Attachment, attachment_id)
    if attachment is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Allegato non trovato")
    return attachment


@router.get("/{attachment_id}/content")
async def content(session: SessionDep, attachment_id: uuid.UUID) -> FileResponse:
    attachment = await session.get(Attachment, attachment_id)
    if attachment is None or not file_path(attachment).exists():
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Allegato non trovato")
    return FileResponse(
        file_path(attachment),
        media_type=attachment.mime,
        filename=attachment.filename,
        content_disposition_type="inline",
    )
