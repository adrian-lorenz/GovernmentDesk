# SPDX-FileCopyrightText: 2026 GovDesk-Mitwirkende
#
# SPDX-License-Identifier: EUPL-1.2

import base64
import io
from zipfile import ZipFile

import pytest
from docx import Document
from PIL import Image
from pypdf import PdfReader
from selectolax.lexbor import LexborHTMLParser

from govdesk.editor.export import to_docx, to_odf, to_pdf
from govdesk.web.routes.editor import _sanitize


@pytest.fixture
def image_url() -> str:
    output = io.BytesIO()
    Image.new("RGB", (36, 24), "navy").save(output, "PNG")
    return "data:image/png;base64," + base64.b64encode(output.getvalue()).decode("ascii")


@pytest.fixture
def editor_html(image_url: str) -> str:
    return _sanitize(
        f"""
        <h2>Aktenführung</h2>
        <p>Dokumente zuordnen.</p>
        <table>
          <caption>Übersicht</caption>
          <thead><tr><th scope="col">Vorgang</th><th scope="col">Status</th></tr></thead>
          <tbody><tr><td>Akten prüfen</td><td>Offen</td></tr></tbody>
        </table>
        <img src="{image_url}" alt="Beispielansicht in Blau">
        <p>Abschluss und Ablage.</p>
        """
    )


def test_editor_retains_raster_images_and_table_semantics(editor_html: str, image_url: str):
    html = LexborHTMLParser(editor_html)
    (image,) = html.css("img")
    assert image.attributes == {"src": image_url, "alt": "Beispielansicht in Blau"}
    assert html.css_first("table caption").text() == "Übersicht"
    assert html.css_first("thead th").attributes["scope"] == "col"
    assert html.css_first("tbody td").text() == "Akten prüfen"


def test_editor_rejects_external_and_invalid_image_sources(image_url: str):
    html = LexborHTMLParser(
        _sanitize(
            f"""
            <img src="https://example.com/image.jpg">
            <img src="data:image/svg+xml;base64,PHN2Zy8+">
            <img src="data:image/png;base64,AAAA">
            <img src="{image_url.replace("image/png", "image/jpeg")}">
            <a href="data:text/html;base64,YQ==">Datenlink</a>
            <a href="https://example.com">Weblink</a>
            """
        )
    )
    assert all("src" not in tag.attributes for tag in html.css("img"))
    blocked, allowed = html.css("a")
    assert "href" not in blocked.attributes
    assert allowed.attributes["href"] == "https://example.com"


def test_docx_preserves_heading_table_and_image_alt_text(editor_html: str):
    document = Document(io.BytesIO(to_docx("Leitfaden", editor_html)))
    assert document.paragraphs[1].style.name == "Heading 2"
    (table,) = document.tables
    assert table.cell(0, 0).text == "Vorgang"
    assert table.cell(1, 1).text == "Offen"
    assert "w:tblHeader" in table.rows[0]._tr.xml
    (image,) = document.inline_shapes
    assert image._inline.docPr.get("descr") == "Beispielansicht in Blau"
    assert document.paragraphs[-1].text == "Abschluss und Ablage."


def test_odt_preserves_table_and_embedded_image(editor_html: str):
    with ZipFile(io.BytesIO(to_odf("Leitfaden", editor_html))) as odt:
        content = odt.read("content.xml").decode("utf-8")
        assert "table:table-header-rows" in content
        assert "Akten prüfen" in content
        assert "<svg:desc>Beispielansicht in Blau</svg:desc>" in content
        assert odt.read("Pictures/image-1.png").startswith(b"\x89PNG")


def test_pdf_preserves_table_text_and_image(editor_html: str):
    pdf = PdfReader(io.BytesIO(to_pdf("Leitfaden", editor_html)))
    text = "\n".join(page.extract_text() for page in pdf.pages)
    assert all(label in text for label in ("Übersicht", "Vorgang", "Offen", "Abschluss und Ablage"))
    assert any(page.images for page in pdf.pages)


def test_exports_handle_image_inside_table_cell(image_url: str):
    nested = _sanitize(
        f"""
        <table>
          <thead><tr><th scope="col">Spalte</th><th scope="col">Vorschau</th></tr></thead>
          <tbody><tr><td>Logo</td><td><img src="{image_url}" alt="Zellenbild"></td></tr></tbody>
        </table>
        """
    )
    docx_doc = Document(io.BytesIO(to_docx("Tabellenbild", nested)))
    assert len(docx_doc.tables) == 1
    assert len(docx_doc.inline_shapes) == 1

    with ZipFile(io.BytesIO(to_odf("Tabellenbild", nested))) as odt:
        content = odt.read("content.xml").decode("utf-8")
        assert "gd_bold" in content
        assert "<svg:desc>Zellenbild</svg:desc>" in content
        assert odt.read("Pictures/image-1.png").startswith(b"\x89PNG")

    pdf = PdfReader(io.BytesIO(to_pdf("Tabellenbild", nested)))
    assert any(page.images for page in pdf.pages)


def test_editor_template_has_outline_table_and_image_controls():
    from pathlib import Path

    tpl = Path("src/govdesk/web/templates/projects/editor.html").read_text(encoding="utf-8")
    assert 'id="editor-outline-count"' in tpl
    assert 'id="editor-insert-toc"' in tpl
    assert 'id="editor-table-toolbar"' in tpl
    assert 'data-table-op="row-below"' in tpl
    assert 'data-table-op="col-right"' in tpl
    assert 'id="editor-image-toolbar"' in tpl
    assert 'id="editor-image-preview"' in tpl
