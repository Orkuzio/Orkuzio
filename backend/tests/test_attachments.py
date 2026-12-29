import base64

import httpx
import pytest

from app.services.attachments import AttachmentError, classify
from tests.conftest import FakeProvider, parse_sse

PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
)


def minimal_pdf(text: str) -> bytes:
    """PDF valido di una pagina con `text`, scritto a mano (niente dipendenze)."""
    stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode()
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    out += b"".join(f"{o:010d} 00000 n \n".encode() for o in offsets)
    out += (
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    )
    return bytes(out)


def test_classify() -> None:
    assert classify("shot.png", "image/png", PNG)[:2] == ("image", "image/png")
    assert classify("incollata", "image/png", PNG)[0] == "image"
    kind, mime, text = classify("note.md", None, b"# Ciao\nmondo")
    assert (kind, mime, text) == ("text", "text/markdown", "# Ciao\nmondo")
    kind, _, text = classify("bolletta.pdf", "application/pdf", minimal_pdf("Totale 123 EUR"))
    assert kind == "pdf" and text is not None and "Totale 123 EUR" in text
    with pytest.raises(AttachmentError, match="non supportato"):
        classify("app.exe", "application/octet-stream", b"MZ\0\0\0binary")


async def _upload(client: httpx.AsyncClient, name: str, data: bytes, mime: str) -> dict:
    response = await client.post("/attachments", files={"file": (name, data, mime)})
    assert response.status_code == 201, response.text
    return response.json()


async def test_upload_and_serve(client: httpx.AsyncClient) -> None:
    meta = await _upload(client, "image.png", PNG, "image/png")
    assert meta["kind"] == "image" and meta["size"] == len(PNG)
    served = await client.get(f"/attachments/{meta['id']}/content")
    assert served.content == PNG and served.headers["content-type"] == "image/png"
    rejected = await client.post(
        "/attachments", files={"file": ("x.bin", b"\0\0\0", "application/octet-stream")}
    )
    assert rejected.status_code == 422


async def test_image_goes_to_vision_model_and_only_once(
    client: httpx.AsyncClient, provider: FakeProvider
) -> None:
    image = await _upload(client, "screenshot.png", PNG, "image/png")
    notes = await _upload(client, "log.txt", b"ERROR budget.service.ts:19", "text/plain")

    response = await client.post(
        "/chat",
        json={"model": "gemma3:12b", "content": "cosa vedi?",
              "attachment_ids": [image["id"], notes["id"]]},
    )  # fmt: skip
    assert response.status_code == 200, response.text
    sent = provider.calls[-1]["messages"][-1]
    assert sent.role == "user" and len(sent.images) == 1 and sent.images[0].mime == "image/png"
    assert "[Attached file: log.txt]" in sent.content and "budget.service.ts:19" in sent.content

    conv_id = parse_sse(response.text)[0][1]["conversation_id"]
    conv = (await client.get(f"/conversations/{conv_id}")).json()
    assert conv["messages"][0]["attachment_ids"] == [image["id"], notes["id"]]
    assert [(a["filename"], a["kind"]) for a in conv["attachments"]] == [
        ("screenshot.png", "image"),
        ("log.txt", "text"),
    ]

    # Turno successivo: l'immagine non viene rimandata, resta una nota col nome.
    await client.post("/chat", json={"conversation_id": conv_id, "content": "e quindi?"})
    replay = provider.calls[-1]["messages"]
    first_user = next(m for m in replay if m.role == "user")
    assert first_user.images == () and "screenshot.png" in first_user.content
    assert "budget.service.ts:19" in first_user.content  # il testo dei file resta


async def test_manual_model_without_vision_is_rejected(client: httpx.AsyncClient) -> None:
    image = await _upload(client, "screenshot.png", PNG, "image/png")
    response = await client.post(
        "/chat",
        json={"model": "qwen3:8b", "content": "cosa vedi?", "attachment_ids": [image["id"]]},
    )
    assert response.status_code == 422 and "non vede le immagini" in response.json()["detail"]


async def test_attachment_only_message_and_unknown_ids(client: httpx.AsyncClient) -> None:
    image = await _upload(client, "a.png", PNG, "image/png")
    ok = await client.post("/chat", json={"model": "gemma3:12b", "attachment_ids": [image["id"]]})
    assert ok.status_code == 200
    empty = await client.post("/chat", json={"content": "  "})
    assert empty.status_code == 422
    unknown = await client.post(
        "/chat",
        json={"model": "gemma3:12b", "content": "x",
              "attachment_ids": ["00000000-0000-0000-0000-000000000000"]},
    )  # fmt: skip
    assert unknown.status_code == 404
