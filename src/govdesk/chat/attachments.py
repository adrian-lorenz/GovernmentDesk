# SPDX-FileCopyrightText: 2026 GovDesk-Mitwirkende
#
# SPDX-License-Identifier: EUPL-1.2

"""Chat-Anhänge: Bilder (multimodal) und Dokumente direkt im Chat verarbeiten
sowie optional dauerhaft in die Projekt-Wissensbasis (Vektor-DB) einbetten."""

import asyncio
import base64
import io
import logging
import uuid
from pathlib import PurePosixPath
from typing import Any

from PIL import Image, ImageOps, UnidentifiedImageError
from sqlalchemy.ext.asyncio import AsyncSession

from govdesk.core.app_settings import RuntimeConfig
from govdesk.core.audit import audit
from govdesk.db.models import ChatMessage, Document, Project, User
from govdesk.documents import storage
from govdesk.documents.parsers.base import UnsupportedFormatError
from govdesk.documents.parsers.registry import SUPPORTED_EXTENSIONS, parser_for
from govdesk.documents.service import DuplicateDocumentError, create_document, enqueue_ingest

logger = logging.getLogger(__name__)

CHAT_IMAGE_EXTENSIONS: dict[str, str] = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
}

CHAT_IMAGE_MIME_TO_EXT: dict[str, str] = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/webp": ".webp",
    "image/gif": ".gif",
}

MAX_ATTACHMENTS_PER_MESSAGE = 5
MAX_ATTACHMENT_BYTES = 20 * 1024 * 1024  # 20 MB pro Datei
MAX_IMAGE_EDGE_PX = 2048
MAX_EXTRACTED_CHARS_PER_FILE = 40_000
MAX_EXTRACTED_CHARS_TOTAL = 60_000

ACCEPT_ATTRIBUTE = ",".join(sorted([*CHAT_IMAGE_EXTENSIONS, *SUPPORTED_EXTENSIONS]))


def format_size(size_bytes: int) -> str:
    if size_bytes >= 1_000_000:
        return f"{size_bytes / 1_000_000:.1f} MB"
    if size_bytes >= 1_000:
        return f"{size_bytes / 1_000:.0f} KB"
    return f"{size_bytes} B"


def _safe_filename(raw_name: str | None, content_type: str | None) -> str:
    base = PurePosixPath((raw_name or "").replace("\\", "/")).name.strip()
    if not base:
        ext = CHAT_IMAGE_MIME_TO_EXT.get((content_type or "").lower(), ".bin")
        return f"anhang{ext}"
    return base[:180]


def _classify(filename: str, content_type: str | None) -> tuple[str, str]:
    """Bestimmt ('image' | 'document', mime_type) oder wirft ValueError."""
    suffix = PurePosixPath(filename.lower()).suffix
    mime = (content_type or "").split(";")[0].strip().lower()

    if suffix in CHAT_IMAGE_EXTENSIONS:
        return "image", CHAT_IMAGE_EXTENSIONS[suffix]
    if not suffix and mime in CHAT_IMAGE_MIME_TO_EXT:
        return "image", mime
    if suffix in SUPPORTED_EXTENSIONS:
        return "document", mime or "application/octet-stream"
    raise ValueError(
        f"Dateityp „{suffix or mime or filename}“ wird im Chat nicht unterstützt. "
        "Erlaubt sind Bilder (PNG, JPG, WEBP, GIF) sowie Dokumente "
        f"({', '.join(SUPPORTED_EXTENSIONS)})."
    )


def _normalize_image(data: bytes, target_mime: str) -> tuple[bytes, str]:
    """Validiert Bildbytes mit Pillow und begrenzt übergroße Bilder auf 2048 px."""
    if not data:
        raise ValueError("Bilddatei ist leer.")
    try:
        with Image.open(io.BytesIO(data)) as img:
            img.load()
            normalized = ImageOps.exif_transpose(img)
            if max(normalized.size) > MAX_IMAGE_EDGE_PX:
                normalized.thumbnail((MAX_IMAGE_EDGE_PX, MAX_IMAGE_EDGE_PX))
                out = io.BytesIO()
                if target_mime == "image/jpeg":
                    if normalized.mode not in {"RGB", "L"}:
                        normalized = normalized.convert("RGB")
                    normalized.save(out, format="JPEG", quality=88, optimize=True)
                    return out.getvalue(), "image/jpeg"
                if normalized.mode not in {"RGB", "RGBA", "L"}:
                    normalized = normalized.convert("RGBA")
                normalized.save(out, format="PNG", optimize=True)
                return out.getvalue(), "image/png"
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        raise ValueError("Bilddatei konnte nicht gelesen werden.") from exc
    return data, target_mime


def _extract_document_text(filename: str, data: bytes, cfg: RuntimeConfig) -> tuple[str, bool]:
    """Extrahiert Text aus einem angehängten Dokument für den Chat-Kontext."""
    try:
        parsed = parser_for(filename, enable_doc_convert=cfg.enable_doc_convert).parse(data)
    except UnsupportedFormatError as exc:
        raise ValueError(str(exc)) from exc
    except Exception as exc:
        raise ValueError(f"Dokument „{filename}“ konnte nicht gelesen werden: {exc}") from exc

    parts: list[str] = []
    last_page: int | None = None
    for block in parsed.blocks:
        if block.page_no is not None and block.page_no != last_page:
            parts.append(f"[Seite {block.page_no}]")
            last_page = block.page_no
        parts.append(block.text)
    full_text = "\n\n".join(parts).strip()
    if len(full_text) > MAX_EXTRACTED_CHARS_PER_FILE:
        return full_text[:MAX_EXTRACTED_CHARS_PER_FILE].rstrip(), True
    return full_text, False


async def save_uploaded_attachments(
    db: AsyncSession,
    project: Project,
    user: User,
    cfg: RuntimeConfig,
    files: list[tuple[str, str | None, bytes]],
    *,
    embed_into_project: bool = False,
    can_edit: bool = False,
) -> tuple[list[dict[str, Any]], list[uuid.UUID]]:
    """Validiert, speichert und parst Chat-Anhänge.

    Liefert ``(attachment_dicts, queued_document_ids)``.
    """
    if len(files) > MAX_ATTACHMENTS_PER_MESSAGE:
        raise ValueError(f"Maximal {MAX_ATTACHMENTS_PER_MESSAGE} Anhänge pro Nachricht erlaubt.")

    attachments: list[dict[str, Any]] = []
    docs_to_enqueue: list[uuid.UUID] = []
    remaining_chars = MAX_EXTRACTED_CHARS_TOTAL

    for raw_name, content_type, data in files:
        if not data:
            continue
        if len(data) > MAX_ATTACHMENT_BYTES:
            max_mb = MAX_ATTACHMENT_BYTES // (1024 * 1024)
            raise ValueError(f"Datei „{raw_name}“ ist zu groß (maximal {max_mb} MB).")
        filename = _safe_filename(raw_name, content_type)
        kind, mime = _classify(filename, content_type)

        if kind == "image":
            store_bytes, mime = await asyncio.to_thread(_normalize_image, data, mime)
            # Sicherstellen, dass Dateiname eine Bild-Endung hat (z. B. bei Clipboard-Paste)
            if not PurePosixPath(filename.lower()).suffix:
                filename = f"{filename}{CHAT_IMAGE_MIME_TO_EXT.get(mime, '.png')}"
            extracted_text = ""
            truncated = False
        else:
            store_bytes = data
            extracted_text, truncated = await asyncio.to_thread(
                _extract_document_text, filename, data, cfg
            )
            if len(extracted_text) > remaining_chars:
                extracted_text = extracted_text[:remaining_chars].rstrip()
                truncated = True
            remaining_chars = max(0, remaining_chars - len(extracted_text))

        att_id = uuid.uuid4()
        rel_path = await asyncio.to_thread(
            storage.store_chat_attachment, project.id, att_id, filename, store_bytes
        )

        document_id: str | None = None
        embed_note: str | None = None
        if embed_into_project and can_edit:
            if kind == "image" and not cfg.ocr_enabled:
                embed_note = "Für Bild-Embeddings zuerst OCR aktivieren"
            else:
                try:
                    doc = await create_document(db, project, filename, store_bytes, mime)
                    document_id = str(doc.id)
                    docs_to_enqueue.append(doc.id)
                    await audit(
                        db,
                        "chat.attachment.embed",
                        actor_user_id=user.id,
                        project_id=project.id,
                        target_type="document",
                        target_id=str(doc.id),
                        meta={"filename": filename, "via": "chat_send"},
                    )
                except (DuplicateDocumentError, UnsupportedFormatError) as exc:
                    embed_note = str(exc)

        attachments.append(
            {
                "id": str(att_id),
                "filename": filename,
                "content_type": mime,
                "kind": kind,
                "size_bytes": len(store_bytes),
                "size_label": format_size(len(store_bytes)),
                "file_path": rel_path,
                "extracted_text": extracted_text,
                "truncated": truncated,
                "document_id": document_id,
                "embed_note": embed_note,
            }
        )

    return attachments, docs_to_enqueue


async def enqueue_embedded_documents(doc_ids: list[uuid.UUID]) -> None:
    """Reiht nach dem DB-Commit alle eingebetteten Chat-Anhänge in den Ingest-Worker ein."""
    for doc_id in doc_ids:
        from govdesk.workers.tasks import ingest_document

        await ingest_document.defer_async(document_id=str(doc_id))


async def embed_attachment_from_message(
    db: AsyncSession,
    project: Project,
    user: User,
    cfg: RuntimeConfig,
    message: ChatMessage,
    attachment_id: str,
) -> tuple[dict[str, Any], Document]:
    """Übernimmt einen bestehenden Chat-Anhang nachträglich in die Projekt-Wissensbasis."""
    items = list(message.attachments or [])
    target_idx: int | None = None
    for idx, item in enumerate(items):
        if item.get("id") == attachment_id:
            target_idx = idx
            break
    if target_idx is None:
        raise KeyError("Anhang nicht gefunden")

    att = dict(items[target_idx])
    if att.get("document_id"):
        existing = await db.get(Document, uuid.UUID(str(att["document_id"])))
        if existing is not None:
            return att, existing

    if att.get("kind") == "image" and not cfg.ocr_enabled:
        raise ValueError(
            "Bild-Anhänge benötigen den OCR-Modus für die Vektor-DB "
            "(Einstellungen → KI & Modelle → OCR)."
        )

    file_path = att.get("file_path")
    if not isinstance(file_path, str) or not file_path:
        raise ValueError("Originaldatei des Anhangs ist nicht mehr vorhanden.")

    try:
        data = await asyncio.to_thread(storage.read_file, file_path)
    except OSError as exc:
        raise ValueError("Anhangsdatei konnte nicht gelesen werden.") from exc

    try:
        doc = await create_document(
            db,
            project,
            str(att.get("filename") or "anhang"),
            data,
            str(att.get("content_type") or "application/octet-stream"),
        )
    except (DuplicateDocumentError, UnsupportedFormatError) as exc:
        raise ValueError(str(exc)) from exc
    att["document_id"] = str(doc.id)
    att["embed_note"] = None
    items[target_idx] = att
    # Neue Liste zuweisen, damit SQLAlchemy die JSONB-Änderung erkennt.
    message.attachments = items
    await audit(
        db,
        "chat.attachment.embed",
        actor_user_id=user.id,
        project_id=project.id,
        target_type="document",
        target_id=str(doc.id),
        meta={"filename": att.get("filename"), "via": "chat_button"},
    )
    await db.flush()
    return att, doc


async def enqueue_single_document(doc: Document) -> None:
    await enqueue_ingest(doc)


def enrich_message_for_llm(
    role: str,
    content: str,
    attachments: list[dict[str, Any]] | None,
    *,
    include_images: bool = True,
) -> dict[str, Any]:
    """Baut eine LLM-Nachricht inkl. angehängter Dokumenttexte und Base64-Bilder."""
    if not attachments:
        return {"role": role, "content": content}

    doc_blocks: list[str] = []
    images: list[dict[str, str]] = []

    for att in attachments:
        kind = att.get("kind")
        filename = str(att.get("filename") or "Anhang")
        if kind == "document":
            text = str(att.get("extracted_text") or "").strip()
            if text:
                suffix = (
                    "\n[Hinweis: Dokumenttext wurde aufgrund der Länge gekürzt.]"
                    if att.get("truncated")
                    else ""
                )
                doc_blocks.append(f"--- Angehängtes Dokument: {filename} ---\n{text}{suffix}")
            else:
                doc_blocks.append(
                    f"--- Angehängtes Dokument: {filename} "
                    "(kein extrahierbarer Text — ggf. Scan ohne OCR) ---"
                )
        elif kind == "image" and include_images:
            file_path = att.get("file_path")
            if isinstance(file_path, str) and file_path:
                try:
                    raw = storage.read_file(file_path)
                    images.append(
                        {
                            "mime_type": str(att.get("content_type") or "image/png"),
                            "data_b64": base64.b64encode(raw).decode("ascii"),
                        }
                    )
                except OSError:
                    logger.warning("Chat-Bildanhang %s nicht mehr auf Disk", file_path)

    full_content = content
    if doc_blocks:
        joined = "\n\n".join(doc_blocks)
        full_content = f"{content}\n\n{joined}" if content else joined

    msg: dict[str, Any] = {"role": role, "content": full_content}
    if images:
        msg["images"] = images
    return msg


def delete_message_attachments_files(messages: list[ChatMessage]) -> None:
    """Räumt gespeicherte Anhangsdateien beim Löschen einer Chat-Sitzung auf."""
    for msg in messages:
        for att in msg.attachments or []:
            path = att.get("file_path")
            if isinstance(path, str) and path:
                storage.delete_file(path)
