"""Generazione e modifica di immagini dalla chat."""

import asyncio
import logging
from collections.abc import AsyncIterator

from fastapi.sse import ServerSentEvent
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agents.auto import (
    Rung,
)
from app.api.schemas import AttachmentOut
from app.db.models import (
    Attachment,
    Conversation,
    Message,
    utcnow,
)
from app.llm.base import (
    ModelProvider,
    ProviderError,
)
from app.llm.images import ImageRequest, is_video_model
from app.services.attachments import (
    create_attachment,
    file_path,
)
from app.services.chat.image_prompt import enhance
from app.services.chat.persistence import _hardware
from app.services.chat.prepare import PreparedChat

log = logging.getLogger(__name__)


# --- immagini ------------------------------------------------------------------------------


async def _generate_images(
    provider: ModelProvider,
    sessionmaker: async_sessionmaker[AsyncSession],
    prepared: PreparedChat,
    rung: Rung,
) -> AsyncIterator[ServerSentEvent]:
    assert prepared.image is not None
    options = prepared.image
    video = is_video_model(rung.model)
    yield ServerSentEvent(
        event="image_status",
        data={"status": "generating", "n": 1 if video else options.n, "video": video},
    )
    generate = getattr(provider, "generate_images", None)
    if generate is None:
        yield ServerSentEvent(
            event="error", data={"message": "Generazione di immagini non disponibile"}
        )
        return
    source: bytes | None = None
    source_mime = "image/png"
    if prepared.image_source_id is not None:
        async with sessionmaker() as session:
            attachment = await session.get(Attachment, prepared.image_source_id)
        if attachment is None:
            yield ServerSentEvent(event="error", data={"message": "Immagine da modificare sparita"})
            return
        source = await asyncio.to_thread(file_path(attachment).read_bytes)
        source_mime = attachment.mime
    mask: bytes | None = None
    if source is not None and options.mask_id is not None:
        async with sessionmaker() as session:
            mask_row = await session.get(Attachment, options.mask_id)
            if mask_row is not None and mask_row.conversation_id is None:
                # Della conversazione: se ne va con lei (eliminazione, reset).
                mask_row.conversation_id = prepared.conversation_id
                await session.commit()
        if mask_row is None or mask_row.kind != "image":
            yield ServerSentEvent(event="error", data={"message": "Maschera non trovata"})
            return
        mask = await asyncio.to_thread(file_path(mask_row).read_bytes)
    rewritten: str | None = None
    if options.enhance and not rung.remote:  # i servizi cloud lo riscrivono già loro
        rewritten = await enhance(
            provider, prepared.prompt, editing=source is not None, video=video
        )
    request = ImageRequest(
        prompt=rewritten or prepared.prompt,
        width=options.width,
        height=options.height,
        quality=options.quality,
        n=options.n,
        seed=options.seed,
        source=source,
        source_mime=source_mime,
        strength=options.strength,
        mask=mask,
        seconds=options.seconds,
    )
    try:
        result = await generate(rung.model, request)
    except ProviderError as exc:
        yield ServerSentEvent(event="error", data={"message": str(exc)})
        return
    if rewritten:
        result.details["prompt"] = rewritten  # si mostra sotto le immagini
    hardware = await _hardware(provider, rung)
    async with sessionmaker() as session:
        saved = []
        for i, image in enumerate(result.images, 1):
            if image.mime.startswith("video/"):
                filename = f"video-{i}.mp4"
            else:
                filename = f"immagine-{i}.{'jpg' if 'jpeg' in image.mime else 'png'}"
            attachment = await asyncio.to_thread(
                create_attachment, filename, image.mime, image.data
            )
            attachment.conversation_id = prepared.conversation_id
            session.add(attachment)
            saved.append(attachment)
        message = Message(
            conversation_id=prepared.conversation_id,
            role="assistant",
            content="",
            attachment_ids=[str(a.id) for a in saved],
            model=rung.model,
            duration_ms=result.duration_ms,
            gpu=(hardware or {}).get("gpu"),
            # Dettagli della generazione (dimensioni, qualità, passi) per la riga sotto le immagini.
            meta={
                "image": {
                    **result.details,
                    "n": len(saved),
                    **(
                        {"source_id": str(prepared.image_source_id)}
                        if prepared.image_source_id
                        else {}
                    ),
                }
            },  # fmt: skip
        )
        session.add(message)
        conversation = await session.get(Conversation, prepared.conversation_id)
        if conversation is not None:
            conversation.updated_at = utcnow()
        await session.commit()
        yield ServerSentEvent(
            event="images",
            data={
                "attachments": [
                    AttachmentOut.model_validate(a).model_dump(mode="json") for a in saved
                ]
            },
        )
        yield ServerSentEvent(
            event="done",
            data={
                "message_id": str(message.id),
                "steps": 1,
                "model": rung.model,
                "remote": rung.remote,
                "duration_ms": result.duration_ms,
                "image": {**result.details, "n": len(saved)},
                **(hardware or {}),
            },
        )
