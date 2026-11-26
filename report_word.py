"""Render the accepted report's HTML article as an editable Word document."""

from base64 import b64decode
from io import BytesIO
from urllib.parse import urlsplit

from bs4 import BeautifulSoup, NavigableString
from docx import Document
from docx.enum.style import WD_STYLE_TYPE
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.opc.constants import RELATIONSHIP_TYPE
from docx.shared import Inches, Pt, RGBColor


def add_hyperlink(paragraph, url, text):
    link = OxmlElement("w:hyperlink")
    link.set(qn("r:id"), paragraph.part.relate_to(url, RELATIONSHIP_TYPE.HYPERLINK, is_external=True))
    run = paragraph.add_run(text)
    run.style = "Report Link"
    link.append(run._element)
    paragraph._p.append(link)


def add_inline(paragraph, node, *, bold=False, italic=False):
    if isinstance(node, NavigableString):
        run = paragraph.add_run(str(node))
        run.bold, run.italic = bold, italic
        return
    if node.get("aria-hidden") == "true":
        return
    if node.name == "img":
        prefix, _, encoded = node.get("src", "").partition(",")
        if prefix not in {"data:image/png;base64", "data:image/jpeg;base64", "data:image/gif;base64",
                          "data:image/bmp;base64", "data:image/tiff;base64", "data:image/webp;base64"}:
            raise ValueError("Word 图像缺少受支持的已验证内嵌数据。")
        data = b64decode(encoded, validate=True)
        if prefix == "data:image/webp;base64":
            from PIL import Image
            with Image.open(BytesIO(data)) as image:
                png = BytesIO()
                image.convert("RGB").save(png, "PNG")
            data = png.getvalue()
        shape = paragraph.add_run().add_picture(BytesIO(data))
        scale = min(1, Inches(5.9) / shape.width, Inches(4.2) / shape.height)
        shape.width, shape.height = int(shape.width * scale), int(shape.height * scale)
        shape._inline.docPr.set("descr", node.get("alt", ""))
        return
    if node.name == "br":
        paragraph.add_run().add_break()
        return
    if node.name == "a" and urlsplit(url := node.get("href", "")).scheme in {"http", "https"}:
        add_hyperlink(paragraph, url, node.get_text(" ", strip=True) or node.get("aria-label", url))
        return
    for child in node.children:
        add_inline(paragraph, child, bold=bold or node.name in {"strong", "b"},
                   italic=italic or node.name in {"em", "i"})


def add_table(document, node):
    rows = [row.find_all(["th", "td"], recursive=False) for row in node.find_all("tr")]
    if not rows or not rows[0]:
        return
    table = document.add_table(rows=0, cols=max(map(len, rows)))
    table.style = "Light Shading Accent 1"
    for row in rows:
        target = table.add_row()
        if any(cell.name == "th" for cell in row):
            target._tr.get_or_add_trPr().append(OxmlElement("w:tblHeader"))
        for cell, source in zip(target.cells, row):
            add_inline(cell.paragraphs[0], source, bold=source.name == "th")


def add_blocks(document, block, list_style=None):
    name = block.name
    classes = set(block.get("class", ()))
    if name in {"button", "textarea", "nav", "script", "style", "summary"} or classes & {
        "contents", "case-copy", "case-chart", "case-chart-range", "endnav", "report-download",
    } or block.get("aria-hidden") == "true":
        return
    if name == "table":
        add_table(document, block)
        return
    if name in {"ul", "ol"}:
        for item in block.find_all("li", recursive=False):
            add_blocks(document, item, "List Number" if name == "ol" else "List Bullet")
        return
    if name in {"h1", "h2", "h3", "h4", "h5", "h6"}:
        add_inline(document.add_heading(level=int(name[1])), block)
        return
    if name in {"p", "li", "figcaption", "dt", "dd", "pre", "blockquote"}:
        paragraph = document.add_paragraph(style=list_style or ("Caption" if name == "figcaption" else None))
        for child in block.children:
            if child.name in {"ul", "ol", "table"}:
                add_blocks(document, child)
            else:
                add_inline(paragraph, child, bold=name == "dt")
        return
    paragraph = None
    for child in block.children:
        if child.name in {"a", "strong", "span", "em", "img"} or isinstance(child, NavigableString) and child.strip():
            if paragraph is None:
                paragraph = document.add_paragraph()
            add_inline(paragraph, child)
        elif child.name:
            paragraph = None
            add_blocks(document, child)


def export_word(html, output):
    article = BeautifulSoup(html.read_text(encoding="utf-8"), "html.parser").find("article", id="report")
    if article is None or article.h1 is None:
        raise ValueError("Word 导出缺少正式报告正文。")
    document = Document()
    document.core_properties.title = article.h1.get_text(" ", strip=True)
    document.core_properties.author = "博主分析报告"
    normal = document.styles["Normal"]
    normal.font.size = Pt(10.5)
    normal.paragraph_format.space_after = Pt(7)
    for name in ("Normal", "Title", "Heading 1", "Heading 2", "Heading 3", "Caption"):
        fonts = document.styles[name]._element.get_or_add_rPr().rFonts
        if fonts is None:
            fonts = OxmlElement("w:rFonts")
            document.styles[name]._element.rPr.append(fonts)
        fonts.set(qn("w:eastAsia"), "Microsoft YaHei")
    link = document.styles.add_style("Report Link", WD_STYLE_TYPE.CHARACTER)
    link.font.color.rgb = RGBColor.from_string("075C85")
    link.font.underline = True
    add_blocks(document, article)
    with output.open("xb") as handle:
        document.save(handle)
