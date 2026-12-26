"""Low-level python-docx helpers shared by the builder, cover and CLI."""
from __future__ import annotations

from typing import Iterable, Sequence

from docx.enum.style import WD_STYLE_TYPE
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor

_THEME_ATTRS = (
    "w:asciiTheme",
    "w:hAnsiTheme",
    "w:eastAsiaTheme",
    "w:cstheme",
)

P_PPR_SHADING_SUCCESSORS = (
    "w:tabs",
    "w:suppressAutoHyphens",
    "w:kinsoku",
    "w:wordWrap",
    "w:overflowPunct",
    "w:topLinePunct",
    "w:autoSpaceDE",
    "w:autoSpaceDN",
    "w:bidi",
    "w:adjustRightInd",
    "w:snapToGrid",
    "w:spacing",
    "w:ind",
    "w:contextualSpacing",
    "w:mirrorIndents",
    "w:suppressOverlap",
    "w:jc",
    "w:textDirection",
    "w:textAlignment",
    "w:textboxTightWrap",
    "w:outlineLvl",
    "w:divId",
    "w:cnfStyle",
    "w:rPr",
    "w:sectPr",
    "w:pPrChange",
)

_TCPR_SHADING_SUCCESSORS = (
    "w:noWrap",
    "w:tcMar",
    "w:textDirection",
    "w:tcFitText",
    "w:vAlign",
    "w:hideMark",
    "w:headers",
    "w:cellIns",
    "w:cellDel",
    "w:cellMerge",
    "w:tcPrChange",
)

_TBLPR_BORDER_SUCCESSORS = (
    "w:shd",
    "w:tblLayout",
    "w:tblCellMar",
    "w:tblLook",
    "w:tblCaption",
    "w:tblDescription",
    "w:tblPrChange",
)


def get_or_add_style(doc, name: str, base: str = "Normal"):
    """Return a paragraph style, creating it based on *base* when absent."""
    try:
        return doc.styles[name]
    except KeyError:
        style = doc.styles.add_style(name, WD_STYLE_TYPE.PARAGRAPH)
        try:
            style.base_style = doc.styles[base]
        except KeyError:
            pass
        return style


def _apply_rfonts(rpr, ascii_name: str, east_asia_name: str) -> None:
    rfonts = rpr.get_or_add_rFonts()
    rfonts.set(qn("w:ascii"), ascii_name)
    rfonts.set(qn("w:hAnsi"), ascii_name)
    rfonts.set(qn("w:eastAsia"), east_asia_name)
    rfonts.set(qn("w:cs"), ascii_name)
    for attr in _THEME_ATTRS:
        key = qn(attr)
        if key in rfonts.attrib:
            del rfonts.attrib[key]


def set_style_font(
    style,
    ascii_name: str,
    east_asia_name: str,
    size: float,
    *,
    bold: bool = False,
) -> None:
    """Set both Latin and East-Asian fonts on a paragraph style."""
    style.font.name = ascii_name
    style.font.size = Pt(size)
    style.font.bold = bold
    style.font.italic = False
    style.font.color.rgb = RGBColor(0, 0, 0)
    _apply_rfonts(style.element.get_or_add_rPr(), ascii_name, east_asia_name)


def set_run_font(
    run,
    ascii_name: str,
    east_asia_name: str,
    size: float,
    *,
    bold: bool = False,
    underline: bool = False,
) -> None:
    """Set font properties on a single run."""
    run.font.name = ascii_name
    run.font.size = Pt(size)
    run.font.bold = bold
    run.font.underline = underline
    run.font.color.rgb = RGBColor(0, 0, 0)
    _apply_rfonts(run._element.get_or_add_rPr(), ascii_name, east_asia_name)


def shade_paragraph(paragraph, fill: str) -> None:
    """Give a paragraph a background fill (used by code blocks)."""
    ppr = paragraph._p.get_or_add_pPr()
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), fill)
    ppr.insert_element_before(shd, *P_PPR_SHADING_SUCCESSORS)


def shade_cell(cell, fill: str) -> None:
    """Give a table cell a background fill (used by table headers)."""
    tcpr = cell._tc.get_or_add_tcPr()
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), fill)
    tcpr.insert_element_before(shd, *_TCPR_SHADING_SUCCESSORS)


def set_table_borders(table, color: str = "808080", size: int = 4) -> None:
    """Draw a single-line border around and inside a table."""
    tblpr = table._tbl.tblPr
    existing = tblpr.find(qn("w:tblBorders"))
    if existing is not None:
        tblpr.remove(existing)
    borders = OxmlElement("w:tblBorders")
    for edge in ("top", "left", "bottom", "right", "insideH", "insideV"):
        el = OxmlElement("w:" + edge)
        el.set(qn("w:val"), "single")
        el.set(qn("w:sz"), str(size))
        el.set(qn("w:space"), "0")
        el.set(qn("w:color"), color)
        borders.append(el)
    tblpr.insert_element_before(borders, *_TBLPR_BORDER_SUCCESSORS)


def set_column_widths(table, widths_cm: Sequence[float]) -> None:
    """Set explicit widths (cm) on all cells of each column."""
    for j, width in enumerate(widths_cm):
        table.columns[j].width = Cm(width)
        for cell in table.columns[j].cells:
            cell.width = Cm(width)


def set_repeat_header(row) -> None:
    """Mark a table row as a repeated header row."""
    trpr = row._tr.get_or_add_trPr()
    header = OxmlElement("w:tblHeader")
    header.set(qn("w:val"), "true")
    trpr.insert_element_before(
        header,
        "w:tblCellSpacing",
        "w:jc",
        "w:hidden",
        "w:ins",
        "w:del",
        "w:trPrChange",
    )


def prevent_row_split(row) -> None:
    """Prevent a table row from breaking across two pages."""
    trpr = row._tr.get_or_add_trPr()
    trpr.insert_element_before(
        OxmlElement("w:cantSplit"),
        "w:trHeight",
        "w:tblHeader",
        "w:tblCellSpacing",
        "w:jc",
        "w:hidden",
        "w:ins",
        "w:del",
        "w:trPrChange",
    )


def iter_paragraphs(container) -> Iterable:
    """Yield paragraphs from a document or a table cell recursively."""
    for paragraph in container.paragraphs:
        yield paragraph
    for table in container.tables:
        for row in table.rows:
            for cell in row.cells:
                yield from iter_paragraphs(cell)
