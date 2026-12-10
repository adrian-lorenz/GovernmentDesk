# SPDX-FileCopyrightText: 2026 GovDesk-Mitwirkende
#
# SPDX-License-Identifier: EUPL-1.2

"""Modell- & Fähigkeits-Test für Chat-LLM, Vision, Dokument-Upload, OCR und RAG.

Ermöglicht Administratoren im Einrichtungs-Wizard sowie unter
``/admin/settings/ki`` per Knopfdruck zu prüfen, ob das gewählte Modell und die
Instanz alle gewünschten Funktionen (Deutsch, Bilder/Vision, Dokumentformate &
Größenlimits, OCR für Scans, Embeddings/Qdrant) vollständig beherrschen.
"""

import asyncio
import base64
import importlib.util
import io
import logging
import shutil
from dataclasses import dataclass
from time import monotonic
from typing import Any, Literal

from PIL import Image, ImageDraw, ImageFont

from govdesk.chat.attachments import (
    MAX_ATTACHMENT_BYTES,
    MAX_ATTACHMENTS_PER_MESSAGE,
    MAX_EXTRACTED_CHARS_PER_FILE,
    MAX_EXTRACTED_CHARS_TOTAL,
    MAX_IMAGE_EDGE_PX,
)
from govdesk.core.app_settings import RuntimeConfig
from govdesk.documents.ocr import MAX_OCR_PAGES, ocr_image
from govdesk.documents.parsers.registry import parser_for
from govdesk.porting import MAX_ARCHIVE_FILES, MAX_UNCOMPRESSED_BYTES
from govdesk.rag.embeddings import embedding_provider_from_config
from govdesk.rag.llm import (
    LLMProvider,
    build_llm_provider,
    get_provider_spec,
    normalize_provider_id,
    retrieve_models,
)
from govdesk.rag.reranker import RerankerClient
from govdesk.rag.vectorstore import VectorStore

logger = logging.getLogger(__name__)

CheckStatus = Literal["ok", "warn", "fail", "skipped"]

KB_MAX_UPLOAD_BYTES = 100 * 1024 * 1024
PORTING_MAX_ARCHIVE_BYTES = 250 * 1024 * 1024

_CHAT_TEST_TIMEOUT = 45.0
_VISION_TEST_TIMEOUT = 60.0
_OCR_TEST_TIMEOUT = 60.0
_EMBED_TEST_TIMEOUT = 30.0


@dataclass(frozen=True)
class CapabilityCheck:
    key: str
    title: str
    icon: str
    status: CheckStatus
    summary: str
    detail: str
    latency_ms: int | None = None
    recommendation: str | None = None


@dataclass(frozen=True)
class FormatCapability:
    extension: str
    label: str
    category: str
    chat_supported: bool
    kb_supported: bool
    status: CheckStatus
    note: str


@dataclass(frozen=True)
class SizeLimitInfo:
    scope: str
    max_file_size: str
    extra: str


@dataclass(frozen=True)
class ModelTestReport:
    provider_id: str
    provider_name: str
    model_id: str
    base_url: str
    checks: list[CapabilityCheck]
    formats: list[FormatCapability]
    limits: list[SizeLimitInfo]

    @property
    def ok_count(self) -> int:
        return sum(1 for c in self.checks if c.status == "ok")

    @property
    def warn_count(self) -> int:
        return sum(1 for c in self.checks if c.status == "warn")

    @property
    def fail_count(self) -> int:
        return sum(1 for c in self.checks if c.status == "fail")

    @property
    def overall_status(self) -> CheckStatus:
        if self.fail_count > 0:
            return "fail"
        if self.warn_count > 0:
            return "warn"
        if self.ok_count > 0:
            return "ok"
        return "skipped"


def _fmt_mib(size_bytes: int) -> str:
    return f"{size_bytes // (1024 * 1024)} MB"


def generate_test_image(text: str = "GOVDESK 42") -> bytes:
    """Erzeugt ein kontrastreiches Mini-PNG im Arbeitsspeicher für Vision- & OCR-Tests."""
    img = Image.new("RGB", (380, 140), color=(255, 255, 255))
    draw = ImageDraw.Draw(img)
    draw.rectangle((8, 8, 371, 131), outline=(30, 64, 175), width=4)
    font = ImageFont.load_default(size=42)
    bbox = draw.textbbox((0, 0), text, font=font)
    text_w = bbox[2] - bbox[0]
    text_h = bbox[3] - bbox[1]
    x = max(16, (380 - text_w) // 2)
    y = max(16, (140 - text_h) // 2 - 4)
    draw.text((x, y), text, fill=(15, 23, 42), font=font)
    out = io.BytesIO()
    img.save(out, format="PNG")
    return out.getvalue()


def _format_error(exc: Exception) -> str:
    text = str(exc).strip() or exc.__class__.__name__
    return text[:260]


def _build_vision_message(provider_id: str, prompt: str, png_bytes: bytes) -> dict[str, Any]:
    b64 = base64.b64encode(png_bytes).decode("ascii")
    spec = get_provider_spec(provider_id)
    if spec.protocol == "ollama":
        return {"role": "user", "content": prompt, "images": [b64]}
    return {
        "role": "user",
        "content": [
            {"type": "text", "text": prompt},
            {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64}"}},
        ],
    }


def collect_format_and_size_capabilities(
    cfg: RuntimeConfig,
) -> tuple[list[FormatCapability], list[SizeLimitInfo]]:
    """Erstellt die vollständige Matrix der Dokumenttypen, Parser & Größenlimits."""
    soffice = shutil.which("soffice") or shutil.which("libreoffice")
    has_pdfium = importlib.util.find_spec("pypdfium2") is not None

    text_ok = True
    try:
        parsed_txt = parser_for("test.txt").parse(b"GovDesk Parsertest")
        parsed_html = parser_for("test.html").parse(b"<html><body><p>GovDesk</p></body></html>")
        text_ok = bool(parsed_txt.blocks and parsed_html.blocks)
    except Exception:
        text_ok = False

    chat_on = cfg.chat_attachments_enabled
    ocr_note = (
        f"Text-Extraktion + Scan-OCR ({cfg.ocr_model})"
        if cfg.ocr_enabled and has_pdfium
        else "Text-Extraktion (Scan-OCR deaktiviert)"
    )

    doc_status: CheckStatus
    if cfg.enable_doc_convert and soffice:
        doc_status = "ok"
        doc_note = "Aktiviert (LibreOffice gefunden)"
    elif cfg.enable_doc_convert and not soffice:
        doc_status = "fail"
        doc_note = "Aktiviert, aber LibreOffice (soffice) fehlt im Container"
    else:
        doc_status = "skipped"
        doc_note = "Optional — unter System & Dienste aktivierbar"

    img_kb_status: CheckStatus = "ok" if cfg.ocr_enabled else "warn"
    img_note = (
        f"Chat: {'Vision/OCR' if chat_on else 'deaktiviert'} · "
        f"Wissensbasis: {'OCR (' + cfg.ocr_model + ')' if cfg.ocr_enabled else 'OCR deaktiviert'}"
    )

    formats = [
        FormatCapability(
            extension=".pdf",
            label="PDF-Dokumente",
            category="Dokument",
            chat_supported=chat_on,
            kb_supported=True,
            status="ok",
            note=ocr_note,
        ),
        FormatCapability(
            extension=".docx",
            label="Word (DOCX)",
            category="Dokument",
            chat_supported=chat_on,
            kb_supported=True,
            status="ok",
            note="Absätze, Überschriften & Tabellen",
        ),
        FormatCapability(
            extension=".odt",
            label="OpenDocument (ODT)",
            category="Dokument",
            chat_supported=chat_on,
            kb_supported=True,
            status="ok",
            note="Behörden-Standardformat (ODF)",
        ),
        FormatCapability(
            extension=".xlsx",
            label="Excel (XLSX)",
            category="Tabelle",
            chat_supported=chat_on,
            kb_supported=True,
            status="ok",
            note="Tabellenblätter & Zellwerte",
        ),
        FormatCapability(
            extension=".pptx",
            label="PowerPoint (PPTX)",
            category="Präsentation",
            chat_supported=chat_on,
            kb_supported=True,
            status="ok",
            note="Folientexte & Tabellen",
        ),
        FormatCapability(
            extension=".txt, .md, .html",
            label="Text, Markdown & HTML",
            category="Text/Web",
            chat_supported=chat_on,
            kb_supported=True,
            status="ok" if text_ok else "fail",
            note="Direkter Volltext-Parser geprüft" if text_ok else "Parser-Fehler",
        ),
        FormatCapability(
            extension=".doc",
            label="Legacy-Word (.doc)",
            category="Dokument",
            chat_supported=bool(chat_on and cfg.enable_doc_convert and soffice),
            kb_supported=bool(cfg.enable_doc_convert and soffice),
            status=doc_status,
            note=doc_note,
        ),
        FormatCapability(
            extension=".png, .jpg, .webp, .gif",
            label="Bilder (Chat & Scans)",
            category="Bild",
            chat_supported=chat_on,
            kb_supported=cfg.ocr_enabled,
            status="ok" if (chat_on or cfg.ocr_enabled) else img_kb_status,
            note=img_note,
        ),
    ]

    limits = [
        SizeLimitInfo(
            scope="Chat-Anhänge (Bilder & Dokumente)",
            max_file_size=f"max. {_fmt_mib(MAX_ATTACHMENT_BYTES)} je Datei",
            extra=(
                f"{'Aktiviert' if chat_on else 'Deaktiviert'} · "
                f"max. {MAX_ATTACHMENTS_PER_MESSAGE} Dateien/Nachricht · "
                f"Text-Budget {MAX_EXTRACTED_CHARS_PER_FILE:,} Zeichen/Datei "
                f"({MAX_EXTRACTED_CHARS_TOTAL:,} gesamt) · Bilder max. {MAX_IMAGE_EDGE_PX} px"
            ).replace(",", "."),
        ),
        SizeLimitInfo(
            scope="Wissensbasis (RAG-Upload)",
            max_file_size=f"max. {_fmt_mib(KB_MAX_UPLOAD_BYTES)} je Datei",
            extra="Mehrfach-Upload aktiv · automatische Zerlegung & Vektor-Einbettung",
        ),
        SizeLimitInfo(
            scope="Scan-OCR (PDF & Bilddateien)",
            max_file_size=f"max. {MAX_OCR_PAGES} Scan-Seiten je PDF",
            extra=(
                f"Aktiviert ({cfg.ocr_model})"
                if cfg.ocr_enabled
                else "Deaktiviert — Scans ohne Textschicht werden übersprungen"
            ),
        ),
        SizeLimitInfo(
            scope="Projekt-Export / -Import (ZIP)",
            max_file_size=f"max. {_fmt_mib(PORTING_MAX_ARCHIVE_BYTES)} Archiv",
            extra=(
                f"max. {_fmt_mib(MAX_UNCOMPRESSED_BYTES)} entpackt · "
                f"max. {MAX_ARCHIVE_FILES} Dateien (ZIP-Bomben-Schutz aktiv)"
            ),
        ),
    ]
    return formats, limits


async def _test_chat(provider: LLMProvider, model: str) -> CapabilityCheck:
    if not model:
        return CapabilityCheck(
            key="chat",
            title="Chat & Deutsch-Verständnis",
            icon="chat",
            status="fail",
            summary="Kein Chat-Modell gewählt",
            detail="Bitte wählen Sie zunächst ein Modell aus oder rufen Sie die Modellliste ab.",
        )
    started = monotonic()
    try:
        reply = await asyncio.wait_for(
            provider.complete(
                [
                    {
                        "role": "system",
                        "content": "Du bist ein präziser Assistent. Antworte kurz auf Deutsch.",
                    },
                    {"role": "user", "content": "Antworte ausschließlich mit dem Wort: BEREIT"},
                ],
                model=model,
                temperature=0.0,
            ),
            timeout=_CHAT_TEST_TIMEOUT,
        )
        latency_ms = int((monotonic() - started) * 1000)
        cleaned = " ".join(reply.split())
        if "bereit" in cleaned.lower():
            return CapabilityCheck(
                key="chat",
                title="Chat & Deutsch-Verständnis",
                icon="chat",
                status="ok",
                summary=f"Modell antwortet präzise ({latency_ms} ms)",
                detail=f"Antwort: „{cleaned[:120]}“",
                latency_ms=latency_ms,
            )
        if cleaned:
            return CapabilityCheck(
                key="chat",
                title="Chat & Deutsch-Verständnis",
                icon="chat",
                status="warn",
                summary=f"Antwort erhalten, aber weicht von Vorgabe ab ({latency_ms} ms)",
                detail=f"Antwort: „{cleaned[:140]}“",
                latency_ms=latency_ms,
                recommendation=(
                    "Das Modell ist erreichbar, hält sich aber nur locker an kurze Systemvorgaben."
                ),
            )
        return CapabilityCheck(
            key="chat",
            title="Chat & Deutsch-Verständnis",
            icon="chat",
            status="fail",
            summary="Leere Antwort vom Modell",
            detail="Der Endpunkt hat HTTP 200 geliefert, aber keinen Text zurückgegeben.",
            latency_ms=latency_ms,
        )
    except TimeoutError:
        return CapabilityCheck(
            key="chat",
            title="Chat & Deutsch-Verständnis",
            icon="chat",
            status="fail",
            summary=f"Zeitüberschreitung nach {int(_CHAT_TEST_TIMEOUT)} s",
            detail="Das Modell antwortet zu langsam oder lädt gerade noch in den Speicher.",
            recommendation="Bei großen lokalen Modellen kurz warten und den Test erneut starten.",
        )
    except Exception as exc:
        return CapabilityCheck(
            key="chat",
            title="Chat & Deutsch-Verständnis",
            icon="chat",
            status="fail",
            summary="Chat-Anfrage fehlgeschlagen",
            detail=_format_error(exc),
            recommendation="Prüfen Sie Endpunkt-URL, API-Schlüssel und den genauen Modellnamen.",
        )


async def _test_vision(
    provider: LLMProvider,
    provider_id: str,
    model: str,
    test_png: bytes,
) -> CapabilityCheck:
    if not model:
        return CapabilityCheck(
            key="vision",
            title="Bilder & Vision (Multimodal)",
            icon="image",
            status="skipped",
            summary="Übersprungen — kein Chat-Modell gewählt",
            detail="",
        )
    started = monotonic()
    msg = _build_vision_message(
        provider_id,
        "Welche Zahl steht auf diesem Bild? Antworte kurz mit der Zahl.",
        test_png,
    )
    try:
        reply = await asyncio.wait_for(
            provider.complete([msg], model=model, temperature=0.0),
            timeout=_VISION_TEST_TIMEOUT,
        )
        latency_ms = int((monotonic() - started) * 1000)
        cleaned = " ".join(reply.split())
        if "42" in cleaned:
            return CapabilityCheck(
                key="vision",
                title="Bilder & Vision (Multimodal)",
                icon="image",
                status="ok",
                summary=f"Testbild korrekt erkannt ({latency_ms} ms)",
                detail=(
                    f"Testbild „GOVDESK 42“ wurde direkt verarbeitet · Antwort: „{cleaned[:120]}“"
                ),
                latency_ms=latency_ms,
            )
        if "govdesk" in cleaned.lower():
            return CapabilityCheck(
                key="vision",
                title="Bilder & Vision (Multimodal)",
                icon="image",
                status="ok",
                summary=f"Multimodal aktiv ({latency_ms} ms)",
                detail=f"Text im Testbild erkannt · Antwort: „{cleaned[:120]}“",
                latency_ms=latency_ms,
            )
        return CapabilityCheck(
            key="vision",
            title="Bilder & Vision (Multimodal)",
            icon="image",
            status="warn",
            summary=f"Bild akzeptiert, Erkennung ungenau ({latency_ms} ms)",
            detail=f"Erwartet „42“ · Antwort: „{cleaned[:140] or '(leer)'}“",
            latency_ms=latency_ms,
            recommendation=(
                "Für Bild-Analysen im Chat empfiehlt sich ein Vision-Modell "
                "(z. B. gemma3:12b, mistral-small, qwen2.5-vl) oder OCR."
            ),
        )
    except TimeoutError:
        return CapabilityCheck(
            key="vision",
            title="Bilder & Vision (Multimodal)",
            icon="image",
            status="fail",
            summary=f"Vision-Test Zeitüberschreitung ({int(_VISION_TEST_TIMEOUT)} s)",
            detail="Das Modell hat nicht rechtzeitig auf das Testbild geantwortet.",
        )
    except Exception as exc:
        return CapabilityCheck(
            key="vision",
            title="Bilder & Vision (Multimodal)",
            icon="image",
            status="fail",
            summary="Modell unterstützt keine direkten Bild-Anhänge",
            detail=_format_error(exc),
            recommendation=(
                "Wählen Sie ein multimodales Vision-Modell oder aktivieren Sie "
                "unten den OCR-Fallback für Bildanhänge."
            ),
        )


async def _test_documents_context(
    provider: LLMProvider,
    model: str,
    cfg: RuntimeConfig,
    formats: list[FormatCapability],
) -> CapabilityCheck:
    supported_count = sum(1 for f in formats if f.status == "ok")
    if not model:
        return CapabilityCheck(
            key="documents",
            title="Dokument-Upload & Auswertung",
            icon="description",
            status="warn",
            summary=f"{supported_count} von {len(formats)} Formatgruppen lokal bereit",
            detail="Kein Chat-Modell gewählt — Kontext-Auswertung nicht geprüft.",
        )

    memo = (
        "Aktenvermerk GD-2026-99\n"
        "Betreff: Förderbescheid Digitalisierung\n"
        "Die genehmigte Fördersumme beträgt genau 12.500 EUR. Zuständig ist Referat 4B."
    )
    started = monotonic()
    try:
        reply = await asyncio.wait_for(
            provider.complete(
                [
                    {
                        "role": "system",
                        "content": (
                            "Beantworte die Frage ausschließlich anhand des "
                            "beigefügten Dokumentauszugs."
                        ),
                    },
                    {
                        "role": "user",
                        "content": (
                            f"[Anhang: vermerk.txt]\n{memo}\n[/Anhang]\n\n"
                            "Wie hoch ist die genehmigte Fördersumme laut Dokument?"
                        ),
                    },
                ],
                model=model,
                temperature=0.0,
            ),
            timeout=_CHAT_TEST_TIMEOUT,
        )
        latency_ms = int((monotonic() - started) * 1000)
        cleaned = " ".join(reply.split())
        if "12.500" in cleaned or "12500" in cleaned:
            return CapabilityCheck(
                key="documents",
                title="Dokument-Upload & Auswertung",
                icon="description",
                status="ok",
                summary=(
                    f"Parser ({supported_count}/{len(formats)}) & "
                    f"Dokument-Auswertung OK ({latency_ms} ms)"
                ),
                detail=(
                    f"Extrahierter Fakt korrekt aus Anhang gelesen · Antwort: „{cleaned[:120]}“ · "
                    f"Chat-Anhänge: {'aktiv' if cfg.chat_attachments_enabled else 'deaktiviert'}"
                ),
                latency_ms=latency_ms,
            )
        return CapabilityCheck(
            key="documents",
            title="Dokument-Upload & Auswertung",
            icon="description",
            status="warn",
            summary=f"Parser bereit, Modell-Extraktion ungenau ({latency_ms} ms)",
            detail=f"Erwartet „12.500 EUR“ · Antwort: „{cleaned[:140]}“",
            latency_ms=latency_ms,
        )
    except Exception as exc:
        return CapabilityCheck(
            key="documents",
            title="Dokument-Upload & Auswertung",
            icon="description",
            status="fail",
            summary="Dokument-Kontext-Test fehlgeschlagen",
            detail=_format_error(exc),
        )


async def _test_ocr(cfg: RuntimeConfig, test_png: bytes) -> CapabilityCheck:
    if not cfg.ocr_enabled:
        return CapabilityCheck(
            key="ocr",
            title="OCR (Scans & Bilder)",
            icon="document_scanner",
            status="skipped",
            summary="OCR ist deaktiviert",
            detail=(
                "Text-PDFs und Office-Dokumente funktionieren weiterhin; "
                "reine Bild-Scans werden ohne OCR übersprungen."
            ),
            recommendation=(
                "Für gescannte PDFs und Bild-OCR unter KI-Einstellungen "
                "aktivieren (z. B. glm-ocr:latest)."
            ),
        )

    installed_res = await retrieve_models("ollama", cfg.ollama_base_url, cfg.ollama_api_key)
    if not installed_res.ok:
        return CapabilityCheck(
            key="ocr",
            title="OCR (Scans & Bilder)",
            icon="document_scanner",
            status="fail",
            summary="Lokales Ollama für OCR nicht erreichbar",
            detail=installed_res.detail,
            recommendation="Prüfen Sie die Ollama-Adresse für lokale Embeddings & OCR.",
        )

    installed = installed_res.model_ids
    ocr_prefix = cfg.ocr_model.split(":")[0]
    has_model = any(
        m == cfg.ocr_model or m.startswith(f"{ocr_prefix}:") or m == ocr_prefix for m in installed
    )
    if not has_model:
        return CapabilityCheck(
            key="ocr",
            title="OCR (Scans & Bilder)",
            icon="document_scanner",
            status="fail",
            summary=f"OCR-Modell „{cfg.ocr_model}“ nicht auf Ollama installiert",
            detail=f"Installierte Ollama-Modelle: {', '.join(installed[:8]) or 'keine'}",
            recommendation=(
                f"Installieren Sie das Modell mit `ollama pull {cfg.ocr_model}` "
                "oder wählen Sie ein vorhandenes Vision-Modell."
            ),
        )

    started = monotonic()
    try:
        extracted = await asyncio.wait_for(ocr_image(cfg, test_png), timeout=_OCR_TEST_TIMEOUT)
        latency_ms = int((monotonic() - started) * 1000)
        cleaned = " ".join(extracted.split())
        if "42" in cleaned or "govdesk" in cleaned.lower():
            return CapabilityCheck(
                key="ocr",
                title="OCR (Scans & Bilder)",
                icon="document_scanner",
                status="ok",
                summary=f"OCR ({cfg.ocr_model}) erkennt Scan-Text korrekt ({latency_ms} ms)",
                detail=(
                    f"Erkannter Text: „{cleaned[:120]}“ · max. {MAX_OCR_PAGES} Scan-Seiten je PDF"
                ),
                latency_ms=latency_ms,
            )
        return CapabilityCheck(
            key="ocr",
            title="OCR (Scans & Bilder)",
            icon="document_scanner",
            status="warn",
            summary=f"OCR antwortet, aber Text weicht ab ({latency_ms} ms)",
            detail=f"Erwartet „GOVDESK 42“ · Erkannt: „{cleaned[:140] or '(leer)'}“",
            latency_ms=latency_ms,
        )
    except TimeoutError:
        return CapabilityCheck(
            key="ocr",
            title="OCR (Scans & Bilder)",
            icon="document_scanner",
            status="fail",
            summary=f"OCR-Zeitüberschreitung nach {int(_OCR_TEST_TIMEOUT)} s",
            detail=f"Das OCR-Modell „{cfg.ocr_model}“ lädt evtl. noch in den Speicher.",
        )
    except Exception as exc:
        return CapabilityCheck(
            key="ocr",
            title="OCR (Scans & Bilder)",
            icon="document_scanner",
            status="fail",
            summary=f"OCR-Test mit „{cfg.ocr_model}“ fehlgeschlagen",
            detail=_format_error(exc),
        )


async def _test_rag(cfg: RuntimeConfig) -> CapabilityCheck:
    store = VectorStore(cfg.qdrant_url)
    try:
        qdrant_ok = await store.is_available()
    finally:
        await store.close()

    reranker_ok = (
        await RerankerClient(cfg.reranker_url).is_available() if cfg.reranker_url else False
    )

    if not qdrant_ok:
        return CapabilityCheck(
            key="rag",
            title="Embeddings & Vektor-DB (RAG)",
            icon="hub",
            status="fail",
            summary=f"Qdrant nicht erreichbar ({cfg.qdrant_url})",
            detail=(
                "Ohne Vektordatenbank können keine Wissensbasen aufgebaut oder durchsucht werden."
            ),
            recommendation="Prüfen Sie den Qdrant-Container und die Qdrant-URL.",
        )

    started = monotonic()
    try:
        emb_provider = embedding_provider_from_config(cfg)
        vectors = await asyncio.wait_for(
            emb_provider.embed(["GovDesk Wissensbasis Verbindungstest"], cfg.embedding_model),
            timeout=_EMBED_TEST_TIMEOUT,
        )
        latency_ms = int((monotonic() - started) * 1000)
        dims = len(vectors[0]) if vectors else 0
        rr_info = (
            "Reranker bereit"
            if reranker_ok
            else ("Reranker lädt/optional" if cfg.reranker_enabled else "Reranker aus")
        )
        if dims != cfg.embedding_dimensions:
            return CapabilityCheck(
                key="rag",
                title="Embeddings & Vektor-DB (RAG)",
                icon="hub",
                status="warn",
                summary=f"Dimensionen weichen ab ({dims} statt {cfg.embedding_dimensions})",
                detail=f"Qdrant OK · {cfg.embedding_model} liefert {dims} Dimensionen · {rr_info}",
                latency_ms=latency_ms,
                recommendation=(
                    f"Setzen Sie die Embedding-Dimensionen auf {dims}, "
                    "damit Qdrant-Collections exakt passen."
                ),
            )
        return CapabilityCheck(
            key="rag",
            title="Embeddings & Vektor-DB (RAG)",
            icon="hub",
            status="ok",
            summary=f"Qdrant & {cfg.embedding_model} ({dims} Dim.) bereit ({latency_ms} ms)",
            detail=f"Qdrant verbunden ({cfg.qdrant_url}) · {rr_info}",
            latency_ms=latency_ms,
        )
    except Exception as exc:
        return CapabilityCheck(
            key="rag",
            title="Embeddings & Vektor-DB (RAG)",
            icon="hub",
            status="fail",
            summary=f"Embedding-Modell „{cfg.embedding_model}“ nicht bereit",
            detail=f"Qdrant OK, aber Embedding fehlgeschlagen: {_format_error(exc)}",
            recommendation=(
                f"Laden Sie das Embedding-Modell herunter (`ollama pull {cfg.embedding_model}`)."
            ),
        )


async def run_model_capability_test(
    cfg: RuntimeConfig,
    *,
    provider_id: str | None = None,
    base_url: str | None = None,
    api_key: str | None = None,
    model_id: str | None = None,
    run_vision: bool = True,
    run_documents: bool = True,
    run_ocr: bool = True,
    run_rag: bool = True,
) -> ModelTestReport:
    """Führt den vollständigen Modell- & Funktions-Test aus."""
    pid = normalize_provider_id(provider_id or cfg.llm_provider)
    spec = get_provider_spec(pid)
    saved = cfg.provider_config(pid)

    effective_url = (base_url or "").strip() or saved.base_url or spec.default_base_url
    effective_key = api_key if api_key is not None else saved.api_key
    effective_model = (
        (model_id or "").strip()
        or saved.model
        or (cfg.default_llm_model if pid == "ollama" else "")
    )

    formats, limits = collect_format_and_size_capabilities(cfg)
    test_png = await asyncio.to_thread(generate_test_image)

    provider = build_llm_provider(pid, effective_url, effective_key)

    checks: list[CapabilityCheck] = []
    chat_check = await _test_chat(provider, effective_model)
    checks.append(chat_check)

    # Wenn Chat nicht erreichbar ist, Vision & Dokument-LLM nicht in Timeouts laufen lassen.
    llm_reachable = chat_check.status in {"ok", "warn"}

    if run_vision:
        if llm_reachable:
            checks.append(await _test_vision(provider, pid, effective_model, test_png))
        else:
            checks.append(
                CapabilityCheck(
                    key="vision",
                    title="Bilder & Vision (Multimodal)",
                    icon="image",
                    status="skipped",
                    summary="Übersprungen — Chat-Modell nicht erreichbar",
                    detail="Beheben Sie zuerst den Chat-Verbindungsfehler.",
                )
            )

    if run_documents:
        if llm_reachable:
            checks.append(await _test_documents_context(provider, effective_model, cfg, formats))
        else:
            supported_count = sum(1 for f in formats if f.status == "ok")
            checks.append(
                CapabilityCheck(
                    key="documents",
                    title="Dokument-Upload & Auswertung",
                    icon="description",
                    status="warn",
                    summary=(
                        f"Lokale Parser ({supported_count}/{len(formats)}) bereit "
                        "— LLM nicht getestet"
                    ),
                    detail=(
                        "Dokument-Parser und Größenlimits sind aktiv; "
                        "Modell-Auswertung wegen Chat-Fehler übersprungen."
                    ),
                )
            )

    if run_ocr:
        checks.append(await _test_ocr(cfg, test_png))

    if run_rag:
        checks.append(await _test_rag(cfg))

    return ModelTestReport(
        provider_id=pid,
        provider_name=spec.name,
        model_id=effective_model or "—",
        base_url=effective_url,
        checks=checks,
        formats=formats,
        limits=limits,
    )
