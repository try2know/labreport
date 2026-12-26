"""Generic cover template generation and ``{{placeholder}}`` filling."""
from __future__ import annotations

import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from docx import Document
from docx.enum.table import WD_ALIGN_VERTICAL, WD_ROW_HEIGHT_RULE, WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt

from .styles import StyleProfile
from .utils import iter_paragraphs, set_run_font

PLACEHOLDER_RE = re.compile(r"\{\{\s*([\w.-]+)\s*\}\}")

# Fields shown on the bundled generic cover. The values are filled from [meta]
# in the report spec (e.g. student_name = "张三").
COVER_FIELDS = (
    ("课程名称：", "course_name"),
    ("课程编号：", "course_code"),
    ("题　　目：", "report_title"),
    ("学生姓名：", "student_name"),
    ("学　　号：", "student_id"),
    ("班　　级：", "class_name"),
    ("指导教师：", "teacher_name"),
    ("提交日期：", "submit_date"),
)

COVER_TITLE = "实验（课程设计）报告"


def _set_page_number_start(section, start: int) -> None:
    sectpr = section._sectPr
    pg_num = sectpr.find(qn("w:pgNumType"))
    if pg_num is None:
        pg_num = OxmlElement("w:pgNumType")
        sectpr.insert_element_before(
            pg_num,
            "w:cols",
            "w:formProt",
            "w:vAlign",
            "w:noEndnote",
            "w:titlePg",
            "w:textDirection",
            "w:bidi",
            "w:rtlGutter",
            "w:docGrid",
            "w:printerSettings",
            "w:sectPrChange",
        )
    pg_num.set(qn("w:start"), str(start))


def _add_page_field(paragraph, profile: StyleProfile) -> None:
    paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER

    def field_run(child) -> None:
        run = paragraph.add_run()
        set_run_font(run, profile.latin_font, profile.body_font, 9)
        run._r.append(child)

    begin = OxmlElement("w:fldChar")
    begin.set(qn("w:fldCharType"), "begin")
    field_run(begin)

    instr = OxmlElement("w:instrText")
    instr.set(qn("xml:space"), "preserve")
    instr.text = " PAGE "
    field_run(instr)

    separate = OxmlElement("w:fldChar")
    separate.set(qn("w:fldCharType"), "separate")
    field_run(separate)

    text = paragraph.add_run("1")
    set_run_font(text, profile.latin_font, profile.body_font, 9)

    end = OxmlElement("w:fldChar")
    end.set(qn("w:fldCharType"), "end")
    field_run(end)


def create_cover_document(profile: StyleProfile | None = None) -> Document:
    """Build a one-page A4 cover with placeholders and page numbering.

    The generated section has a hidden first-page footer, a default footer with
    a PAGE field, and page numbering starting at 0, so the report body starts at
    page 1. Replace ``templates/cover.docx`` with your own school cover if that
    is what you need; the builder only relies on the cover being the first page.
    """
    profile = profile or StyleProfile()
    doc = Document()
    section = doc.sections[0]
    section.page_width = Cm(21.0)
    section.page_height = Cm(29.7)
    section.left_margin = Cm(3.2)
    section.right_margin = Cm(3.2)
    section.top_margin = Cm(1.8)
    section.bottom_margin = Cm(1.8)
    section.header_distance = Cm(0.8)
    section.footer_distance = Cm(0.9)
    section.different_first_page_header_footer = True
    _set_page_number_start(section, 0)

    title = doc.add_paragraph()
    title.alignment = WD_ALIGN_PARAGRAPH.CENTER
    title.paragraph_format.space_before = Pt(48)
    title.paragraph_format.space_after = Pt(30)
    title.paragraph_format.line_spacing = 1.0
    title_run = title.add_run(COVER_TITLE)
    set_run_font(title_run, profile.latin_font, profile.heading_font, 26, bold=True)

    table = doc.add_table(rows=len(COVER_FIELDS), cols=2)
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    table.autofit = False
    widths = (3.8, 10.8)
    for j, width in enumerate(widths):
        table.columns[j].width = Cm(width)
    for i, (label, key) in enumerate(COVER_FIELDS):
        row = table.rows[i]
        row.height = Cm(1.05)
        row.height_rule = WD_ROW_HEIGHT_RULE.AT_LEAST
        for j, width in enumerate(widths):
            row.cells[j].width = Cm(width)
            row.cells[j].vertical_alignment = WD_ALIGN_VERTICAL.CENTER
        label_p = row.cells[0].paragraphs[0]
        label_p.alignment = WD_ALIGN_PARAGRAPH.RIGHT
        label_p.paragraph_format.space_before = Pt(0)
        label_p.paragraph_format.space_after = Pt(0)
        label_run = label_p.add_run(label)
        set_run_font(label_run, profile.latin_font, profile.body_font, 12)

        value_p = row.cells[1].paragraphs[0]
        value_p.alignment = WD_ALIGN_PARAGRAPH.LEFT
        value_p.paragraph_format.space_before = Pt(0)
        value_p.paragraph_format.space_after = Pt(0)
        value_run = value_p.add_run("{{" + key + "}}")
        set_run_font(
            value_run, profile.latin_font, profile.body_font, 12, underline=True
        )

    # Page number in the default footer (body pages only).
    footer = section.footer
    footer_p = footer.paragraphs[0]
    footer_p.text = ""
    _add_page_field(footer_p, profile)

    # School name at the bottom of the cover; hidden from the body pages.
    first_footer = section.first_page_footer
    first_footer_p = first_footer.paragraphs[0]
    first_footer_p.text = ""
    first_footer_p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    school_run = first_footer_p.add_run("{{school_name}}")
    set_run_font(school_run, profile.latin_font, profile.body_font, 16, bold=True)

    return doc


def create_body_document(profile: StyleProfile | None = None) -> Document:
    """Build a clean A4 body-only document (no cover page; page numbers start at 1)."""
    profile = profile or StyleProfile()
    doc = Document()
    section = doc.sections[0]
    section.page_width = Cm(21.0)
    section.page_height = Cm(29.7)
    section.left_margin = Cm(3.2)
    section.right_margin = Cm(3.2)
    section.top_margin = Cm(1.8)
    section.bottom_margin = Cm(1.8)
    section.header_distance = Cm(0.8)
    section.footer_distance = Cm(0.9)
    section.different_first_page_header_footer = False
    _set_page_number_start(section, 1)
    footer_p = section.footer.paragraphs[0]
    footer_p.text = ""
    _add_page_field(footer_p, profile)
    return doc


def create_cover_docx(path: str | Path, profile: StyleProfile | None = None) -> Path:
    """Write the generic cover template to *path* and return the path."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    create_cover_document(profile).save(path)
    return path


def _has_reference(section, kind: str, reference_type: str) -> bool:
    """Return True if the section already has this header/footer reference.

    Accessing ``section.header`` on a section without a reference creates a new
    header part. In LibreOffice (and possibly other renderers) adding empty
    header references can make the first-page footer fallback behave wrongly,
    so we only inspect parts that already exist.
    """
    for ref in section._sectPr.findall(qn(f"w:{kind}Reference")):
        if ref.get(qn("w:type")) == reference_type:
            return True
    return False


def fill_placeholders(
    doc, mapping: Mapping[str, Any] | None = None
) -> set[str]:
    """Replace ``{{key}}`` placeholders in the cover, returning missing keys.

    Replacement is performed per run, which preserves the underline and font
    formatting of the template. Generated covers keep each placeholder in a
    single run. If you edit a cover in Word and a placeholder gets split across
    runs, rewrite it as one run or fill it manually.
    """
    mapping = dict(mapping or {})
    missing: set[str] = set()

    def replace(paragraph) -> None:
        for run in paragraph.runs:
            if "{{" not in run.text:
                continue

            def repl(match: re.Match[str]) -> str:
                key = match.group(1)
                if key in mapping:
                    return str(mapping[key])
                missing.add(key)
                return match.group(0)

            run.text = PLACEHOLDER_RE.sub(repl, run.text)

    for paragraph in iter_paragraphs(doc):
        replace(paragraph)

    # The bundled cover puts the school name in the first-page footer. Scan
    # existing headers/footers as well so custom covers can use placeholders
    # there too. Creating missing header parts here is intentionally avoided.
    for section in doc.sections:
        parts = []
        if _has_reference(section, "header", "default"):
            parts.append(section.header)
        if _has_reference(section, "header", "first"):
            parts.append(section.first_page_header)
        if _has_reference(section, "footer", "default"):
            parts.append(section.footer)
        if _has_reference(section, "footer", "first"):
            parts.append(section.first_page_footer)
        for part in parts:
            try:
                for paragraph in iter_paragraphs(part):
                    replace(paragraph)
            except Exception:
                # Some templates/parts are malformed; placeholder filling is
                # best-effort and must never break report generation.
                continue
    return missing
