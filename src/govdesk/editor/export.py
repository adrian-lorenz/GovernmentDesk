# SPDX-FileCopyrightText: 2026 GovDesk-Mitwirkende
#
# SPDX-License-Identifier: EUPL-1.2

"""Export der Editor-Struktur nach DOCX, ODF und PDF."""

import io
import re
from dataclasses import dataclass, field
from html.parser import HTMLParser

from govdesk.editor.media import EditorImage, decode_editor_image

_BLOCK_TAGS = {"p", "div", "h1", "h2", "h3", "h4", "li", "blockquote"}
_BOLD = {"b", "strong"}
_ITALIC = {"i", "em"}
_UNDERLINE = {"u"}


@dataclass
class _Run:
    text: str
    bold: bool = False
    italic: bool = False
    underline: bool = False


@dataclass
class _Block:
    type: str  # "h1".."h4" | "p" | "li" | "quote"
    ordered: bool = False
    runs: list[_Run] = field(default_factory=list)


@dataclass
class _Image:
    resource: EditorImage
    alt: str


@dataclass
class _Cell:
    header: bool
    blocks: list[_Block | _Image] = field(default_factory=list)


@dataclass
class _Table:
    rows: list[list[_Cell]] = field(default_factory=list)
    caption: str = ""

    @property
    def column_count(self) -> int:
        return max(map(len, self.rows), default=0)

    @property
    def has_header(self) -> bool:
        return bool(self.rows and all(cell.header for cell in self.rows[0]))


class _BlockParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.blocks: list[_Block | _Image | _Table] = []
        self._table: _Table | None = None
        self._cell: _Cell | None = None
        self._row: list[_Cell] | None = None
        self._caption = False
        self._nested_tables = 0
        self._cur: _Block | None = None
        self._b = self._i = self._u = 0
        self._lists: list[str] = []

    def _append(self, block: _Block | _Image) -> None:
        if self._cell is not None:
            self._cell.blocks.append(block)
        elif self._table is None:
            self.blocks.append(block)

    def _flush(self) -> None:
        if self._cur and any(r.text.strip() for r in self._cur.runs):
            self._append(self._cur)
        self._cur = None

    def handle_starttag(self, tag: str, attrs: list) -> None:
        if tag == "table":
            if self._table is not None:
                self._nested_tables += 1
            else:
                self._flush()
                self._table = _Table()
            return
        if self._nested_tables:
            return
        if tag == "caption" and self._table is not None:
            self._caption = True
        elif tag == "tr" and self._table is not None:
            self._row = []
        elif tag in ("th", "td") and self._row is not None:
            self._cell = _Cell(header=tag == "th")
            self._row.append(self._cell)
        elif tag == "img":
            attributes = dict(attrs)
            image = decode_editor_image(attributes.get("src") or "")
            if image is not None:
                self._flush()
                self._append(_Image(image, attributes.get("alt") or ""))
        if tag in ("ul", "ol"):
            self._lists.append(tag)
            return
        if tag == "br" and self._cur is not None:
            self._cur.runs.append(_Run("\n"))
            return
        if tag in _BLOCK_TAGS:
            self._flush()
            if tag == "li":
                ordered = bool(self._lists) and self._lists[-1] == "ol"
                self._cur = _Block("li", ordered=ordered)
            elif tag == "blockquote":
                self._cur = _Block("quote")
            else:
                self._cur = _Block(tag if tag[0] == "h" else "p")
            return
        if tag in _BOLD:
            self._b += 1
        elif tag in _ITALIC:
            self._i += 1
        elif tag in _UNDERLINE:
            self._u += 1

    def handle_endtag(self, tag: str) -> None:
        if self._nested_tables:
            if tag == "table":
                self._nested_tables -= 1
            return
        if tag == "caption":
            self._caption = False
        elif tag in ("th", "td") and self._cell is not None:
            self._flush()
            self._cell = None
        elif tag == "tr" and self._table is not None:
            if self._row:
                self._table.rows.append(self._row)
            self._row = None
        elif tag == "table" and self._table is not None:
            if self._table.rows:
                self.blocks.append(self._table)
            self._table = None
        if tag in ("ul", "ol"):
            if self._lists:
                self._lists.pop()
        elif tag in _BLOCK_TAGS:
            self._flush()
        elif tag in _BOLD and self._b:
            self._b -= 1
        elif tag in _ITALIC and self._i:
            self._i -= 1
        elif tag in _UNDERLINE and self._u:
            self._u -= 1

    def handle_data(self, data: str) -> None:
        text = re.sub(r"\s+", " ", data)
        if not text:
            return
        if self._caption and self._table is not None:
            self._table.caption += text
            return
        if self._table is not None and self._cell is None:
            return
        if self._cur is None:
            self._cur = _Block("p")
        self._cur.runs.append(_Run(text, bool(self._b), bool(self._i), bool(self._u)))

    def close(self) -> None:
        super().close()
        self._flush()


def _parse(html: str) -> list[_Block | _Image | _Table]:
    parser = _BlockParser()
    parser.feed(html or "")
    parser.close()
    return parser.blocks


def _image_size(
    image: EditorImage, max_width: float, max_height: float, units_per_pixel: float
) -> tuple[float, float]:
    scale = min(max_width / image.width, max_height / image.height, units_per_pixel)
    return image.width * scale, image.height * scale


def to_docx(title: str, html: str) -> bytes:
    from docx import Document
    from docx.oxml import OxmlElement
    from docx.shared import Emu

    doc = Document()
    doc.add_heading(title, level=0)
    section = doc.sections[0]
    page_w = int(section.page_width or 7559040)
    page_h = int(section.page_height or 10692000)
    width = page_w - int(section.left_margin or 0) - int(section.right_margin or 0)
    height = page_h - int(section.top_margin or 0) - int(section.bottom_margin or 0)

    def write_picture(paragraph, image: _Image, max_width: int) -> None:
        w, h = _image_size(image.resource, max_width, height * 0.85, 914400 / 96)
        picture = paragraph.add_run().add_picture(
            io.BytesIO(image.resource.content), Emu(int(w)), Emu(int(h))
        )
        picture._inline.docPr.set("descr", image.alt)

    def write_runs(paragraph, runs: list[_Run], *, header: bool = False) -> None:
        for run in runs:
            written = paragraph.add_run(run.text)
            written.bold = run.bold or header
            written.italic = run.italic
            written.underline = run.underline

    for block in _parse(html):
        if isinstance(block, _Image):
            write_picture(doc.add_paragraph(), block, width)
            continue
        if isinstance(block, _Table):
            if block.caption.strip():
                doc.add_paragraph(block.caption.strip(), style="Caption")
            table = doc.add_table(rows=len(block.rows), cols=block.column_count)
            table.style = "Table Grid"
            if block.has_header:
                table.rows[0]._tr.get_or_add_trPr().append(OxmlElement("w:tblHeader"))
            for table_row, cells in zip(table.rows, block.rows, strict=True):
                for dest, cell in zip(table_row.cells, cells, strict=False):
                    for index, content in enumerate(cell.blocks):
                        paragraph = dest.paragraphs[0] if index == 0 else dest.add_paragraph()
                        if isinstance(content, _Image):
                            col_width = dest.width or (width // max(block.column_count, 1))
                            write_picture(paragraph, content, int(col_width * 0.9))
                        else:
                            write_runs(paragraph, content.runs, header=cell.header)
            continue
        if block.type in ("h1", "h2", "h3", "h4"):
            para = doc.add_paragraph(style=f"Heading {block.type[1]}")
        elif block.type == "li":
            para = doc.add_paragraph(style="List Number" if block.ordered else "List Bullet")
        elif block.type == "quote":
            para = doc.add_paragraph(style="Quote")
        else:
            para = doc.add_paragraph()
        write_runs(para, block.runs)
    buffer = io.BytesIO()
    doc.save(buffer)
    return buffer.getvalue()


def _runs_markup(runs: list[_Run]) -> str:
    """Runs → reportlab-Inline-Markup (<b>/<i>/<u>), Text escaped."""
    from xml.sax.saxutils import escape

    parts = []
    for run in runs:
        text = escape(run.text)
        if run.bold:
            text = f"<b>{text}</b>"
        if run.italic:
            text = f"<i>{text}</i>"
        if run.underline:
            text = f"<u>{text}</u>"
        parts.append(text)
    return "".join(parts) or "&nbsp;"


def to_pdf(title: str, html: str) -> bytes:
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.lib.units import cm
    from reportlab.platypus import (
        Image as PDFImage,
    )
    from reportlab.platypus import (
        ListFlowable,
        ListItem,
        Paragraph,
        SimpleDocTemplate,
        Spacer,
        Table,
        TableStyle,
    )

    buffer = io.BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        title=title,
        leftMargin=2.5 * cm,
        rightMargin=2.5 * cm,
        topMargin=2 * cm,
        bottomMargin=2 * cm,
    )
    styles = getSampleStyleSheet()
    heading = {"h1": "Heading1", "h2": "Heading2", "h3": "Heading3", "h4": "Heading4"}
    from xml.sax.saxutils import escape as _esc

    flow = [Paragraph(_esc(title), styles["Title"]), Spacer(1, 0.4 * cm)]
    pending: list = []

    def flush_list() -> None:
        nonlocal pending
        if pending:
            ordered = pending[0][1]
            items = [ListItem(Paragraph(m, styles["BodyText"])) for m, _ in pending]
            flow.append(ListFlowable(items, bulletType="1" if ordered else "bullet"))
            pending = []

    def picture(block: _Image, max_width: float) -> PDFImage:
        w, h = _image_size(block.resource, max_width, doc.height * 0.8, 72 / 96)
        return PDFImage(io.BytesIO(block.resource.content), width=w, height=h)

    for block in _parse(html):
        if isinstance(block, _Image):
            flush_list()
            flow.append(picture(block, doc.width - 12))
            continue
        if isinstance(block, _Table):
            flush_list()
            if block.caption.strip():
                flow.append(Paragraph(_esc(block.caption.strip()), styles["BodyText"]))
            col_width = (doc.width - 12) / block.column_count
            grid = []
            for cells in block.rows:
                row = []
                for cell in cells:
                    content = []
                    for item in cell.blocks:
                        if isinstance(item, _Image):
                            content.append(picture(item, max(1, col_width - 12)))
                        else:
                            markup = _runs_markup(item.runs)
                            if cell.header:
                                markup = f"<b>{markup}</b>"
                            content.append(Paragraph(markup, styles["BodyText"]))
                    row.append(content or "")
                grid.append(row + [""] * (block.column_count - len(row)))
            style = TableStyle(
                [("GRID", (0, 0), (-1, -1), 0.5, "#64748b"), ("VALIGN", (0, 0), (-1, -1), "TOP")]
            )
            flow.append(
                Table(
                    grid,
                    colWidths=[col_width] * block.column_count,
                    repeatRows=int(block.has_header),
                    splitInRow=1,
                    style=style,
                )
            )
            continue
        if block.type == "li":
            pending.append((_runs_markup(block.runs), block.ordered))
            continue
        flush_list()
        markup = _runs_markup(block.runs)
        style = styles[heading[block.type]] if block.type in heading else styles["BodyText"]
        flow.append(Paragraph(markup, style))
    flush_list()

    doc.build(flow)
    return buffer.getvalue()


def to_odf(title: str, html: str) -> bytes:
    from odf.draw import Frame
    from odf.draw import Image as ODFImage
    from odf.opendocument import OpenDocumentText
    from odf.style import Style, TableCellProperties, TextProperties
    from odf.svg import Desc
    from odf.table import Table, TableCell, TableColumn, TableHeaderRows, TableRow
    from odf.text import H, List, ListItem, P, Span

    doc = OpenDocumentText()
    styles = {}
    for name, props in (
        ("gd_bold", {"fontweight": "bold"}),
        ("gd_italic", {"fontstyle": "italic"}),
        ("gd_ul", {"textunderlinestyle": "solid", "textunderlinewidth": "auto"}),
    ):
        st = Style(name=name, family="text")
        st.addElement(TextProperties(**props))
        doc.automaticstyles.addElement(st)
        styles[name] = st

    def fill(element, runs: list[_Run], *, header: bool = False) -> None:
        for run in runs:
            style = None
            if run.bold or header:
                style = styles["gd_bold"]
            elif run.italic:
                style = styles["gd_italic"]
            elif run.underline:
                style = styles["gd_ul"]
            if style is not None:
                element.addElement(Span(stylename=style, text=run.text))
            else:
                element.addText(run.text)

    cell_style = Style(name="gd_cell", family="table-cell")
    cell_style.addElement(TableCellProperties(border="0.5pt solid #64748b", padding="0.08in"))
    doc.automaticstyles.addElement(cell_style)
    next_image = 0
    next_table = 0

    def image_paragraph(block: _Image, max_width: float) -> P:
        nonlocal next_image
        next_image += 1
        fmt = "png" if block.resource.format == "PNG" else "jpeg"
        path = doc.addPicture(
            f"Pictures/image-{next_image}.{fmt}", f"image/{fmt}", block.resource.content
        )
        w, h = _image_size(block.resource, max_width, 18, 2.54 / 96)
        frame = Frame(anchortype="as-char", width=f"{w:.3f}cm", height=f"{h:.3f}cm")
        frame.addElement(ODFImage(href=path, type="simple", show="embed", actuate="onLoad"))
        frame.addElement(Desc(text=block.alt))
        paragraph = P()
        paragraph.addElement(frame)
        return paragraph

    doc.text.addElement(H(outlinelevel=1, text=title))
    pending: List | None = None
    for block in _parse(html):
        if isinstance(block, _Image):
            pending = None
            doc.text.addElement(image_paragraph(block, 16))
            continue
        if isinstance(block, _Table):
            pending = None
            next_table += 1
            if block.caption.strip():
                doc.text.addElement(P(text=block.caption.strip()))
            table = Table(name=f"Tabelle {next_table}")
            table.addElement(TableColumn(numbercolumnsrepeated=block.column_count))
            for index, cells in enumerate(block.rows):
                row = TableRow()
                for cell in cells:
                    dest = TableCell(stylename=cell_style)
                    for item in cell.blocks:
                        if isinstance(item, _Image):
                            dest.addElement(image_paragraph(item, 15 / block.column_count))
                        else:
                            para = P()
                            fill(para, item.runs, header=cell.header)
                            dest.addElement(para)
                    if not cell.blocks:
                        dest.addElement(P())
                    row.addElement(dest)
                for _ in range(block.column_count - len(cells)):
                    row.addElement(TableCell(stylename=cell_style))
                if index == 0 and block.has_header:
                    header = TableHeaderRows()
                    header.addElement(row)
                    table.addElement(header)
                else:
                    table.addElement(row)
            doc.text.addElement(table)
            continue
        if block.type == "li":
            if pending is None:
                pending = List()
                doc.text.addElement(pending)
            item = ListItem()
            para = P()
            fill(para, block.runs)
            item.addElement(para)
            pending.addElement(item)
            continue
        pending = None
        if block.type in ("h1", "h2", "h3", "h4"):
            element = H(outlinelevel=int(block.type[1]) + 1)
        else:
            element = P()
        fill(element, block.runs)
        doc.text.addElement(element)

    buffer = io.BytesIO()
    doc.save(buffer)
    return buffer.getvalue()
