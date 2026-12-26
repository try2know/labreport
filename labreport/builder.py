"""The :class:`Report` builder: a small, predictable DOCX report DSL."""
from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from docx import Document
from docx.enum.table import WD_ALIGN_VERTICAL, WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml.ns import qn
from docx.shared import Cm, Pt

from .cover import create_body_document, create_cover_document, fill_placeholders
from .styles import (
    STYLE_BODY,
    STYLE_CAPTION,
    STYLE_CODE,
    STYLE_TABLE,
    StyleProfile,
    apply_styles,
)
from .utils import (
    prevent_row_split,
    set_column_widths,
    set_repeat_header,
    set_run_font,
    set_table_borders,
    shade_cell,
    shade_paragraph,
)

_BOLD_OR_CODE = re.compile(r"\*\*(.+?)\*\*|`([^`\n]+)`", re.S)
_CODE_SPAN = re.compile(r"`([^`\n]+)`")


def _flatten(text: Any) -> str:
    """Treat line breaks in prose as spaces (TOML block strings are pretty)."""
    return re.sub(r"\s*\n\s*", " ", str(text)).strip()


def _cover_ends_with_page_break(doc) -> bool:
    paragraphs = doc.paragraphs
    if not paragraphs:
        return False
    for br in paragraphs[-1]._p.iter(qn("w:br")):
        if br.get(qn("w:type")) == "page":
            return True
    return False


def _trim_cover(doc, keep_paragraphs: int) -> None:
    """Remove everything after the first *keep_paragraphs* top-level paragraphs."""
    if isinstance(keep_paragraphs, bool) or not isinstance(keep_paragraphs, int):
        raise ValueError("cover_paragraphs 必须是整数")
    if keep_paragraphs < 0:
        raise ValueError("keep_cover_paragraphs 不能为负数")
    body = doc.element.body
    count = 0
    remove: list = []
    for child in list(body.iterchildren()):
        if child.tag == qn("w:sectPr"):
            continue
        if child.tag == qn("w:p"):
            count += 1
            if count > keep_paragraphs:
                remove.append(child)
        elif count >= keep_paragraphs:
            remove.append(child)
    for el in remove:
        body.remove(el)


class Report:
    """Build a Chinese lab / course-design report in DOCX.

    Parameters
    ----------
    cover:
        Path to a DOCX cover template. The template should contain only the
        cover page. When omitted, ``no_cover`` decides between a clean body-only
        document (``True``) and the bundled generic cover (``False``).
    no_cover:
        If True and no ``cover`` template is given, build directly from page 1
        of body text without generating a cover page (default in CLI/spec builds).
    meta:
        Values used to replace ``{{key}}`` placeholders on the cover. For a
        school cover without placeholders, ``meta`` is simply ignored.
    style:
        A :class:`StyleProfile`, or a mapping of style overrides.
    keep_cover_paragraphs:
        Optional count used when the template contains extra pages after the
        cover. Everything after the Nth body paragraph is removed.
    """

    def __init__(
        self,
        cover: str | Path | None = None,
        *,
        meta: Mapping[str, Any] | None = None,
        style: StyleProfile | Mapping[str, Any] | None = None,
        keep_cover_paragraphs: int | None = None,
        no_cover: bool = False,
    ) -> None:
        if cover is not None and no_cover:
            raise ValueError("不能同时指定封面模板 cover 和 no_cover=True")
        self.profile = (
            style
            if isinstance(style, StyleProfile)
            else StyleProfile.from_dict(style)
        )
        if cover is None and no_cover:
            self.doc = create_body_document(self.profile)
        elif cover is None:
            self.doc = create_cover_document(self.profile)
        else:
            cover_path = Path(cover)
            if not cover_path.is_file():
                raise FileNotFoundError(f"找不到封面模板：{cover_path}")
            self.doc = Document(str(cover_path))
        if keep_cover_paragraphs is not None and not no_cover:
            _trim_cover(self.doc, keep_cover_paragraphs)

        apply_styles(self.doc, self.profile)
        self._cover_ends_with_break = True if no_cover else _cover_ends_with_page_break(self.doc)
        self.missing_placeholders = set() if no_cover else fill_placeholders(self.doc, meta)
        self._started = False

        # Clear python-docx template metadata (author/comments/2013 timestamps)
        # while preserving user-specified title and author from meta.
        props = self.doc.core_properties
        props.title = str(meta.get("report_title") or "") if meta else ""
        props.author = str(meta.get("student_name") or "") if meta else ""
        props.last_modified_by = ""
        props.comments = ""
        props.keywords = ""
        props.subject = ""
        props.category = ""
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        props.created = now
        props.modified = now

    # ------------------------------------------------------------------ ready
    def _ensure_started(self) -> bool:
        """Put the first body block on a new page; return True if just started."""
        if not self._started:
            if not self._cover_ends_with_break:
                self.doc.add_page_break()
            self._started = True
            return True
        return False

    def page_break(self) -> None:
        """Start a new page at the current position."""
        just_started = self._ensure_started()
        if not just_started:
            self.doc.add_page_break()

    # -------------------------------------------------------------- text runs
    def _add_code_run(self, paragraph, text: str, *, bold: bool, size: float) -> None:
        run = paragraph.add_run(text)
        set_run_font(
            run,
            self.profile.code_font,
            self.profile.body_font,
            size,
            bold=bold,
        )

    def _add_bold_segment(self, paragraph, text: str, *, code_size: float) -> None:
        pos = 0
        for match in _CODE_SPAN.finditer(text):
            if match.start() > pos:
                paragraph.add_run(text[pos : match.start()]).bold = True
            self._add_code_run(
                paragraph, match.group(1), bold=True, size=code_size
            )
            pos = match.end()
        if pos < len(text):
            paragraph.add_run(text[pos:]).bold = True

    def _add_inline(
        self,
        paragraph,
        text: str,
        *,
        code_size: float,
        base_bold: bool = False,
    ) -> None:
        pos = 0
        for match in _BOLD_OR_CODE.finditer(text):
            if match.start() > pos:
                run = paragraph.add_run(text[pos : match.start()])
                if base_bold:
                    run.bold = True
            if match.group(1) is not None:
                self._add_bold_segment(paragraph, match.group(1), code_size=code_size)
            else:
                self._add_code_run(
                    paragraph, match.group(2), bold=base_bold, size=code_size
                )
            pos = match.end()
        if pos < len(text):
            run = paragraph.add_run(text[pos:])
            if base_bold:
                run.bold = True

    def _maybe_left_align(self, paragraph, text: str) -> None:
        if not self.profile.left_align_long_code:
            return
        threshold = self.profile.long_code_threshold
        if any(
            len(token) > threshold
            for token in _CODE_SPAN.findall(text)
        ):
            paragraph.paragraph_format.alignment = WD_ALIGN_PARAGRAPH.LEFT

    # ----------------------------------------------------------------- headings
    def h1(self, text: str, *, page_break: bool | None = None) -> None:
        just_started = self._ensure_started()
        p = self.doc.add_paragraph(style="Heading 1")
        p.add_run(_flatten(text))
        if page_break is None:
            page_break = not just_started
        elif just_started:
            page_break = False
        p.paragraph_format.page_break_before = bool(page_break)

    def h2(self, text: str) -> None:
        self._ensure_started()
        p = self.doc.add_paragraph(style="Heading 2")
        p.add_run(_flatten(text))

    def h3(self, text: str) -> None:
        self._ensure_started()
        p = self.doc.add_paragraph(style="Heading 3")
        p.add_run(_flatten(text))

    # ---------------------------------------------------------------- paragraphs
    def p(self, text: Any) -> None:
        self._ensure_started()
        flat = _flatten(text)
        p = self.doc.add_paragraph(style=STYLE_BODY)
        self._maybe_left_align(p, flat)
        self._add_inline(p, flat, code_size=self.profile.inline_code_size)

    def plain(self, text: Any) -> None:
        """A body paragraph without first-line indent (notes, references, ...)."""
        self._ensure_started()
        flat = _flatten(text)
        p = self.doc.add_paragraph(style=STYLE_BODY)
        p.paragraph_format.first_line_indent = Pt(0)
        self._maybe_left_align(p, flat)
        self._add_inline(p, flat, code_size=self.profile.inline_code_size)

    def ref(self, text: Any) -> None:
        """Reference-list entry with a hanging indent."""
        self._ensure_started()
        flat = _flatten(text)
        p = self.doc.add_paragraph(style=STYLE_BODY)
        p.paragraph_format.first_line_indent = Cm(-0.75)
        p.paragraph_format.left_indent = Cm(0.75)
        p.paragraph_format.line_spacing = 1.25
        p.paragraph_format.alignment = WD_ALIGN_PARAGRAPH.LEFT
        self._add_inline(p, flat, code_size=self.profile.inline_code_size)

    def bullets(self, items: Sequence[Any]) -> None:
        """Simple bullet list (each item becomes one indented paragraph)."""
        self._ensure_started()
        for item in items:
            flat = _flatten(item)
            p = self.doc.add_paragraph(style=STYLE_BODY)
            p.paragraph_format.left_indent = Cm(0.75)
            p.paragraph_format.first_line_indent = Cm(-0.75)
            p.paragraph_format.alignment = WD_ALIGN_PARAGRAPH.LEFT
            p.add_run("• ")
            self._add_inline(p, flat, code_size=self.profile.inline_code_size)

    # -------------------------------------------------------------------- tables
    def table(
        self,
        caption: str | None,
        headers: Sequence[Any],
        rows: Sequence[Sequence[Any]],
        widths: Sequence[float] | None = None,
    ) -> None:
        self._ensure_started()
        headers = list(headers)
        rows = [list(row) for row in rows]
        if not headers:
            raise ValueError("表格至少需要一列表头")
        if any(len(row) != len(headers) for row in rows):
            raise ValueError("表格每一行的列数必须与表头一致")

        if caption:
            cap = self.doc.add_paragraph(caption, style=STYLE_CAPTION)
            cap.paragraph_format.keep_with_next = True

        table = self.doc.add_table(rows=1 + len(rows), cols=len(headers))
        table.alignment = WD_TABLE_ALIGNMENT.CENTER
        table.autofit = False
        set_table_borders(table, self.profile.table_border_color)

        section = self.doc.sections[-1]
        available = section.page_width.cm - section.left_margin.cm - section.right_margin.cm
        if widths is None:
            widths = [available / len(headers)] * len(headers)
        widths = [float(w) for w in widths]
        if len(widths) != len(headers):
            raise ValueError("widths 的长度必须与表头列数相同")
        if sum(widths) > available + 0.05:
            raise ValueError(
                f"表格宽度合计 {sum(widths):.2f} cm 超过版心宽度 {available:.2f} cm"
            )
        set_column_widths(table, widths)

        prev_split = table.rows[0]
        prevent_row_split(prev_split)
        set_repeat_header(table.rows[0])

        for j, htext in enumerate(headers):
            cell = table.rows[0].cells[j]
            cell.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
            cell.text = ""
            p = cell.paragraphs[0]
            p.style = STYLE_TABLE
            self._add_inline(
                p,
                _flatten(htext),
                code_size=self.profile.table_size * 0.9,
                base_bold=True,
            )
            shade_cell(cell, self.profile.table_header_fill)

        for i, row in enumerate(rows, start=1):
            prevent_row_split(table.rows[i])
            for j, value in enumerate(row):
                cell = table.rows[i].cells[j]
                cell.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
                cell.text = ""
                p = cell.paragraphs[0]
                p.style = STYLE_TABLE
                self._add_inline(
                    p,
                    _flatten(value),
                    code_size=self.profile.table_size * 0.9,
                )

    # ------------------------------------------------------------------- figures
    def figure(
        self,
        path: str | Path,
        caption: str | None,
        *,
        width: float = 14.0,
    ) -> None:
        self._ensure_started()
        image_path = Path(path)
        if not image_path.is_file():
            raise FileNotFoundError(f"找不到图片：{image_path}")
        section = self.doc.sections[-1]
        available = section.page_width.cm - section.left_margin.cm - section.right_margin.cm
        if width > available + 0.05:
            raise ValueError(
                f"图片宽度 {width:.2f} cm 超过版心宽度 {available:.2f} cm"
            )
        p = self.doc.add_paragraph()
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p.paragraph_format.first_line_indent = Pt(0)
        p.paragraph_format.line_spacing = 1.0
        p.paragraph_format.space_before = Pt(6)
        p.paragraph_format.space_after = Pt(2)
        p.paragraph_format.keep_with_next = bool(caption)
        p.add_run().add_picture(str(image_path), width=Cm(width))
        if caption:
            self.doc.add_paragraph(caption, style=STYLE_CAPTION)

    # ---------------------------------------------------------------------- code
    def code(self, text: Any) -> None:
        self._ensure_started()
        lines = str(text).replace("\t", "    ").strip("\n").split("\n")
        for line in lines:
            p = self.doc.add_paragraph(style=STYLE_CODE)
            shade_paragraph(p, self.profile.code_background)
            p.add_run(line if line.strip() else " ")

    # ---------------------------------------------------------------------- save
    def save(self, path: str | Path) -> Path:
        out = Path(path)
        out.parent.mkdir(parents=True, exist_ok=True)
        self.doc.save(str(out))
        return out
