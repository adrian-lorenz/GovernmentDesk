# SPDX-FileCopyrightText: 2026 GovDesk-Mitwirkende
#
# SPDX-License-Identifier: EUPL-1.2

"""Unit-Tests für Chat-Anhänge (Bilder & Dokumente), Multimodale LLM-Formatierung
und Einbettung in die Projekt-Wissensbasis (Vektor-DB)."""

import io
import uuid
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from PIL import Image

from govdesk.chat.attachments import (
    _classify,
    _extract_document_text,
    _normalize_image,
    enrich_message_for_llm,
)
from govdesk.core.app_settings import build_runtime_config
from govdesk.core.config import Settings
from govdesk.documents import storage
from govdesk.rag.llm import _format_ollama_messages, _format_openai_messages
from govdesk.web.deps import templates


def _make_png(width: int = 40, height: int = 30) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (width, height), color=(49, 84, 184)).save(buf, format="PNG")
    return buf.getvalue()


def test_multimodale_nachrichten_formatierung_ollama_und_openai():
    msgs = [
        {"role": "system", "content": "Du bist ein Assistent."},
        {
            "role": "user",
            "content": "Was zeigt dieses Bild?",
            "images": [{"mime_type": "image/png", "data_b64": "QUJDRA=="}],
        },
    ]

    ollama_msgs = _format_ollama_messages(msgs)
    assert ollama_msgs[0] == {"role": "system", "content": "Du bist ein Assistent."}
    assert ollama_msgs[1]["images"] == ["QUJDRA=="]
    assert ollama_msgs[1]["content"] == "Was zeigt dieses Bild?"

    openai_msgs = _format_openai_messages(msgs)
    assert openai_msgs[0] == {"role": "system", "content": "Du bist ein Assistent."}
    content = openai_msgs[1]["content"]
    assert isinstance(content, list)
    assert content[0] == {"type": "text", "text": "Was zeigt dieses Bild?"}
    assert content[1] == {
        "type": "image_url",
        "image_url": {"url": "data:image/png;base64,QUJDRA=="},
    }


def test_classify_und_bild_normalisierung():
    assert _classify("screenshot.png", "image/png") == ("image", "image/png")
    assert _classify("foto.JPG", None) == ("image", "image/jpeg")
    assert _classify("zwischenablage", "image/webp") == ("image", "image/webp")
    assert _classify("bericht.pdf", "application/pdf")[0] == "document"

    with pytest.raises(ValueError):
        _classify("programm.exe", "application/octet-stream")

    small_png = _make_png(64, 48)
    out_bytes, mime = _normalize_image(small_png, "image/png")
    assert mime == "image/png"
    assert out_bytes == small_png

    huge_png = _make_png(3000, 1500)
    resized_bytes, mime2 = _normalize_image(huge_png, "image/png")
    assert mime2 == "image/png"
    with Image.open(io.BytesIO(resized_bytes)) as resized:
        assert max(resized.size) <= 2048

    with pytest.raises(ValueError):
        _normalize_image(b"kein echtes bild", "image/png")


def test_dokument_textextraktion_und_llm_anreicherung(tmp_path, monkeypatch):
    monkeypatch.setattr(storage, "get_settings", lambda: Settings(data_dir=tmp_path))
    cfg = build_runtime_config({}, env=Settings(data_dir=tmp_path))

    text, truncated = _extract_document_text(
        "notiz.md", b"# Besprechung\n\nWichtiger Beschluss zum Haushalt.", cfg
    )
    assert "Haushalt" in text
    assert truncated is False

    pid = uuid.uuid4()
    att_id = uuid.uuid4()
    rel = storage.store_chat_attachment(pid, att_id, "bild.png", _make_png())

    enriched = enrich_message_for_llm(
        "user",
        "Bitte zusammenfassen",
        [
            {
                "id": "doc-1",
                "filename": "notiz.md",
                "kind": "document",
                "extracted_text": text,
                "truncated": False,
            },
            {
                "id": str(att_id),
                "filename": "bild.png",
                "kind": "image",
                "content_type": "image/png",
                "file_path": rel,
            },
        ],
    )
    assert "Angehängtes Dokument: notiz.md" in enriched["content"]
    assert "Haushalt" in enriched["content"]
    assert len(enriched["images"]) == 1
    assert enriched["images"][0]["mime_type"] == "image/png"


def test_chat_anhang_und_vektor_db_nachfrage_templates():
    project = SimpleNamespace(id="proj-1", name="Testprojekt")
    chat = SimpleNamespace(id="chat-1", title="Testchat", updated_at=datetime.now(UTC))

    # 1. Composer zeigt Anhang-Button, Multipart-Upload & Vektor-DB-Checkbox für Editoren
    chat_html = templates.env.get_template("chats/chat.html").render(
        platform_name="GovDesk",
        platform_logo_hash=None,
        branding_primary_color="#3154b8",
        branding_primary_on_color="#ffffff",
        branding_accent_color="#0f7b6c",
        branding_ui_scale=100,
        theme="dark",
        theme_policy="both",
        asset_v="1",
        csrf_token="tok",
        current_user=None,
        url_for=lambda name, **kw: f"/static/{kw.get('path', '')}",
        project=project,
        chat=chat,
        messages=[],
        chats=[chat],
        chat_configs=[],
        current_config=None,
        model_chat_enabled=True,
        chat_attachments_enabled=True,
        accept_attachments=".png,.pdf",
        can_edit=True,
        can_manage=True,
        editor_visible=False,
    )
    assert 'hx-encoding="multipart/form-data"' in chat_html
    assert 'id="gd-chat-attach-btn"' in chat_html
    assert 'name="in_wissensbasis"' in chat_html
    assert "Vektor-DB" in chat_html

    # 1b. Wenn per Admin-Setting abgeschaltet, fehlen Button, File-Input und Embed-Prompt
    chat_disabled_html = templates.env.get_template("chats/chat.html").render(
        platform_name="GovDesk",
        platform_logo_hash=None,
        branding_primary_color="#3154b8",
        branding_primary_on_color="#ffffff",
        branding_accent_color="#0f7b6c",
        branding_ui_scale=100,
        theme="dark",
        theme_policy="both",
        asset_v="1",
        csrf_token="tok",
        current_user=None,
        url_for=lambda name, **kw: f"/static/{kw.get('path', '')}",
        project=project,
        chat=chat,
        messages=[],
        chats=[chat],
        chat_configs=[],
        current_config=None,
        model_chat_enabled=True,
        chat_attachments_enabled=False,
        accept_attachments=".png,.pdf",
        can_edit=True,
        can_manage=True,
        editor_visible=False,
    )
    assert 'id="gd-chat-attach-btn"' not in chat_disabled_html
    assert 'id="gd-chat-files"' not in chat_disabled_html
    assert 'name="in_wissensbasis"' not in chat_disabled_html

    # RuntimeConfig liest chat_attachments_enabled (Default True, abschaltbar)
    from govdesk.core.secrets import seal_value

    assert build_runtime_config({}, env=Settings()).chat_attachments_enabled is True
    assert (
        build_runtime_config(
            {"chat_attachments_enabled": seal_value(False)}, env=Settings()
        ).chat_attachments_enabled
        is False
    )

    # 2. Anhang-Partial zeigt Einbetten-Button wenn noch nicht eingebettet, sonst Status-Badge
    att_html = templates.env.get_template("partials/_chat_attachments.html").render(
        project=project,
        chat=chat,
        message_id="msg-1",
        can_edit=True,
        attachments=[
            {
                "id": "att-1",
                "filename": "vertrag.pdf",
                "kind": "document",
                "size_label": "120 KB",
                "document_id": None,
            },
            {
                "id": "att-2",
                "filename": "screenshot.png",
                "kind": "image",
                "size_label": "45 KB",
                "document_id": "doc-99",
            },
        ],
    )
    assert "/projects/proj-1/chats/chat-1/messages/msg-1/attachments/att-1/embed" in att_html
    assert "In Vektor-DB (Wissensbasis) einbetten?" in att_html
    assert "In Vektor-DB (Wissensbasis)" in att_html
    assert "/projects/proj-1/chats/chat-1/attachments/att-2" in att_html
