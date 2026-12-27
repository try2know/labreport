"""Post-build checks for a rendered LabReport DOCX.

The command complements ``validate``: ``validate`` checks the TOML/JSON spec,
while ``check-report`` checks the actual DOCX that will be delivered.  It looks
at page count, placeholders, page-number fields, heading/caption/reference
consistency, body/heading typography and document metadata.  It never uses
Microsoft Word COM.

Page count is obtained from LibreOffice.  A user can pass ``--page-count`` to
avoid rendering, or point the command at a LibreOffice Kit CLI with
``--node``/``--kit-cli`` (also accepted through ``LABREPORT_NODE`` and
``LABREPORT_LIBREOFFICE_KIT_CLI``).  Without any of these, the content checks
still run and a warning is returned.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import uuid
import zipfile
from dataclasses import replace
from pathlib import Path

from docx import Document
from docx.oxml.ns import qn

from .spec import load_spec
from .styles import StyleProfile

__all__ = ["check_report", "count_pages", "format_check_text"]

PLACEHOLDER_PATTERNS = [
    re.compile(r"【待补充[^】]*】"),
    re.compile(r"【待填写[^】]*】"),
    re.compile(r"请填写"),
    re.compile(r"\bTODO\b", re.I),
]


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", str(text)).strip()


def _east_asia(style) -> str | None:
    rpr = style.element.find(qn("w:rPr"))
    if rpr is None:
        return None
    rfonts = rpr.find(qn("w:rFonts"))
    if rfonts is None:
        return None
    return rfonts.get(qn("w:eastAsia"))


def _remove_tree_quiet(path: Path) -> None:
    """Best-effort temp cleanup that never raises and avoids bulk-delete shims."""
    try:
        for item in sorted(path.rglob("*"), key=lambda p: len(p.parts), reverse=True):
            try:
                if item.is_dir():
                    item.rmdir()
                else:
                    item.unlink()
            except OSError:
                pass
        try:
            path.rmdir()
        except OSError:
            pass
    except Exception:  # noqa: BLE001 - temp cleanup must never fail the check
        pass


def _page_count_with_kit(
    docx_path: Path,
    node: str,
    kit_cli: str,
    *,
    workdir: Path | None = None,
    timeout: int = 180,
) -> int:
    """Render page 1 with the DSH/LibreOffice Kit CLI and read its manifest.

    A private directory is created next to the DOCX (whose parent is normally
    writable) instead of under TEMP; this also works in the DSH Windows sandbox
    where the Kit cannot create directories under a Python tempfile ACL.
    """
    base = workdir or docx_path.parent
    temp_root = base / f".labreport-check-{uuid.uuid4().hex}"
    temp_root.mkdir()
    try:
        outdir = temp_root / "render"
        result = subprocess.run(
            [
                node,
                kit_cli,
                "render",
                "--input",
                str(docx_path),
                "--output-dir",
                str(outdir),
                "--pages",
                "1",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
        if result.returncode != 0:
            raise RuntimeError((result.stderr or result.stdout or "render failed").strip()[-1200:])
        payload = json.loads(result.stdout)
        return int(payload["pageCount"])
    finally:
        # Cleanup must never fail the check: some Windows sandboxes intercept
        # shutil.rmtree and can raise SystemExit when the temp dir is locked.
        _remove_tree_quiet(temp_root)


def _page_count_with_soffice(docx_path: Path) -> int:
    from .pdf import export_pdf, find_soffice

    if not find_soffice():
        raise RuntimeError("未找到 LibreOffice（soffice）")
    try:
        import fitz  # PyMuPDF, optional [pdf] extra
    except ImportError as exc:
        raise RuntimeError("统计 PDF 页数需要 PyMuPDF，请安装 pip install -e \".[pdf]\"") from exc
    import tempfile

    tmp_dir = Path(tempfile.mkdtemp(prefix="labreport-check-"))
    try:
        pdf_path = export_pdf(docx_path, tmp_dir / "report.pdf")
        with fitz.open(pdf_path) as pdf:
            return int(pdf.page_count)
    finally:
        _remove_tree_quiet(tmp_dir)


def count_pages(
    docx_path: str | Path,
    *,
    page_count: int | None = None,
    node: str | None = None,
    kit_cli: str | None = None,
) -> tuple[int | None, str | None, str | None]:
    """Return ``(pages, source, error)``.

    ``source`` is ``"provided"``, ``"libreoffice-kit"``, or ``"soffice"``.
    """
    if page_count is not None:
        return int(page_count), "provided", None
    docx = Path(docx_path).resolve()
    if not (node and kit_cli):
        from .capabilities import discover_kit

        d_node, d_kit = discover_kit()
        node = node or d_node
        kit_cli = kit_cli or d_kit
    if node and kit_cli:
        try:
            return _page_count_with_kit(docx, node, kit_cli), "libreoffice-kit", None
        except Exception as exc:  # noqa: BLE001 - diagnostic should be returned
            return None, None, f"LibreOffice Kit 统计失败：{exc}"
    try:
        return _page_count_with_soffice(docx), "soffice", None
    except Exception as exc:  # noqa: BLE001
        return None, None, str(exc)


def format_check_text(result: dict) -> str:
    lines = [f"检查报告：{result['docx']}"]
    if result.get("pages") is not None:
        lines.append(f"总页数：{result['pages']}；正文页数：{result.get('body_pages')}")
    lines.append("结果：通过" if result.get("ok") else "结果：未通过")
    for issue in result.get("issues", []):
        lines.append(f"  [问题] {issue.get('code')}: {issue.get('message')}")
    for warning in result.get("warnings", []):
        lines.append(f"  [提示] {warning.get('code')}: {warning.get('message')}")
    return "\n".join(lines)


def check_report(
    docx_path: str | Path,
    *,
    spec_path: str | Path | None = None,
    min_body_pages: int | None = None,
    max_body_pages: int | None = None,
    cover_pages: int = 1,
    numbering: str = "global",
    page_count: int | None = None,
    node: str | None = None,
    kit_cli: str | None = None,
    body_size: float | None = None,
    line_spacing: float | None = None,
    first_line_indent: float | None = None,
    h1_size: float | None = None,
    h2_size: float | None = None,
    h3_size: float | None = None,
) -> dict:
    """Check a rendered DOCX and return a JSON-serializable result."""
    docx = Path(docx_path).resolve()
    if not docx.is_file():
        raise FileNotFoundError(f"找不到 DOCX：{docx}")
    doc = Document(str(docx))
    issues: list[dict] = []
    warnings: list[dict] = []

    paragraphs: list[tuple[str, str]] = [
        (p.style.name if p.style else "", _norm(p.text)) for p in doc.paragraphs if p.text.strip()
    ]
    texts = [text for _, text in paragraphs]
    full_text = "\n".join(texts)

    spec: dict | None = None
    if spec_path is not None:
        spec = load_spec(spec_path)

    pages, page_source, page_error = count_pages(
        docx,
        page_count=page_count,
        node=node,
        kit_cli=kit_cli,
    )
    body_pages = None if pages is None else max(0, pages - cover_pages)
    if pages is None:
        if min_body_pages is not None or max_body_pages is not None:
            issues.append(
                {
                    "code": "PAGE_COUNT_UNAVAILABLE",
                    "message": page_error or "无法统计页数；请安装/指定 LibreOffice 或传入 --page-count",
                }
            )
        else:
            warnings.append(
                {
                    "code": "PAGE_COUNT_UNAVAILABLE",
                    "message": page_error or "无法统计页数；请安装/指定 LibreOffice 或传入 --page-count",
                }
            )
    else:
        if min_body_pages is not None and body_pages < min_body_pages:
            issues.append(
                {
                    "code": "BODY_PAGE_COUNT",
                    "message": f"正文 {body_pages} 页，要求不少于 {min_body_pages} 页",
                }
            )
        if max_body_pages is not None and body_pages > max_body_pages:
            issues.append(
                {
                    "code": "BODY_PAGE_COUNT",
                    "message": f"正文 {body_pages} 页，要求不超过 {max_body_pages} 页",
                }
            )

    for pattern in PLACEHOLDER_PATTERNS:
        for match in pattern.findall(full_text):
            issues.append({"code": "PLACEHOLDER", "message": f"发现占位符：{match}"})

    with zipfile.ZipFile(docx) as zf:
        footer_xml = ""
        for name in zf.namelist():
            if name.startswith("word/footer") and name.endswith(".xml"):
                footer_xml += zf.read(name).decode("utf-8", errors="replace")
        document_xml = zf.read("word/document.xml").decode("utf-8", errors="replace")
    if "PAGE" not in footer_xml:
        issues.append({"code": "PAGE_NUMBER_FIELD", "message": "页脚未发现 PAGE 域"})
    if cover_pages > 0 and "titlePg" not in document_xml:
        issues.append({"code": "COVER_PAGE_NUMBER", "message": "未发现 titlePg，封面可能显示页码"})

    styles = {s.name: s for s in doc.styles}
    expected: StyleProfile | None = None
    if spec is not None and isinstance(spec.get("style"), dict):
        expected = StyleProfile.from_dict(spec["style"])
    style_overrides = {
        "body_size": body_size,
        "body_line_spacing": line_spacing,
        "body_first_line_indent": first_line_indent,
        "h1_size": h1_size,
        "h2_size": h2_size,
        "h3_size": h3_size,
    }
    style_overrides = {k: v for k, v in style_overrides.items() if v is not None}
    if style_overrides:
        expected = replace(expected or StyleProfile(), **style_overrides)

    body_style = styles.get("LR Body") or styles.get("Normal")
    if expected is not None and body_style is not None:
        size = body_style.font.size.pt if body_style.font.size else None
        east = _east_asia(body_style)
        latin = body_style.font.name
        line = body_style.paragraph_format.line_spacing
        first = body_style.paragraph_format.first_line_indent
        if size is None or abs(size - expected.body_size) > 0.1:
            issues.append(
                {
                    "code": "BODY_FONT_SIZE",
                    "message": f"正文样式字号为 {size}，要求 {expected.body_size}pt",
                }
            )
        if east and east != expected.body_font:
            issues.append(
                {
                    "code": "BODY_EAST_ASIA_FONT",
                    "message": f"正文中文字体为 {east}，要求 {expected.body_font}",
                }
            )
        if latin and latin != expected.latin_font:
            issues.append(
                {
                    "code": "BODY_LATIN_FONT",
                    "message": f"正文西文字体为 {latin}，要求 {expected.latin_font}",
                }
            )
        if line is None or abs(float(line) - expected.body_line_spacing) > 0.01:
            issues.append(
                {
                    "code": "BODY_LINE_SPACING",
                    "message": f"正文行距为 {line}，要求 {expected.body_line_spacing}",
                }
            )
        if first is None or abs(first.pt - expected.body_first_line_indent) > 0.6:
            issues.append(
                {
                    "code": "BODY_FIRST_LINE_INDENT",
                    "message": f"正文首行缩进为 {first.pt if first else None}pt，要求 {expected.body_first_line_indent}pt",
                }
            )
    elif body_style is None:
        warnings.append({"code": "BODY_STYLE_NOT_FOUND", "message": "未找到 LR Body/Normal 样式"})

    heading = styles.get("Heading 1")
    if expected is not None and heading is not None:
        size = heading.font.size.pt if heading.font.size else None
        east = _east_asia(heading)
        if size is None or abs(size - expected.h1_size) > 0.1:
            issues.append(
                {
                    "code": "H1_FONT_SIZE",
                    "message": f"Heading 1 字号为 {size}，要求 {expected.h1_size}pt",
                }
            )
        if east and east != expected.heading_font:
            issues.append(
                {
                    "code": "H1_EAST_ASIA_FONT",
                    "message": f"Heading 1 中文字体为 {east}，要求 {expected.heading_font}",
                }
            )
    elif heading is None:
        issues.append({"code": "HEADING_STYLE_MISSING", "message": "未找到 Heading 1 样式"})

    cp = doc.core_properties
    if cp.author and str(cp.author).strip().lower() == "python-docx":
        warnings.append({"code": "METADATA_AUTHOR", "message": "文档作者仍为 python-docx"})
    if cp.comments and "python-docx" in str(cp.comments).lower():
        warnings.append({"code": "METADATA_COMMENTS", "message": "文档备注仍为 python-docx 默认值"})
    if cp.created and cp.created.year < 2020:
        warnings.append({"code": "METADATA_CREATED", "message": f"文档创建时间仍为 {cp.created}"})

    if spec:
        sections = spec.get("sections") or []
        for level, style_name in ((1, "Heading 1"), (2, "Heading 2"), (3, "Heading 3")):
            expected_headings = [
                _norm(block.get("text", ""))
                for block in sections
                if block.get("type") == f"h{level}"
            ]
            actual_headings = [text for style, text in paragraphs if style.startswith(style_name)]
            for text in expected_headings:
                if text not in actual_headings:
                    issues.append(
                        {
                            "code": f"H{level}_MISSING",
                            "message": f"缺少 H{level} 标题：{text}",
                        }
                    )

        captions: list[str] = []
        for block in sections:
            if block.get("type") in ("table", "figure") and block.get("caption"):
                captions.append(_norm(block["caption"]))
        caption_texts = set(captions)
        non_caption_text = "\n".join(text for text in texts if text not in caption_texts)
        for caption in captions:
            if caption not in texts:
                issues.append({"code": "CAPTION_MISSING", "message": f"文档中未找到题注：{caption}"})
            kind, number = _parse_caption(caption)
            if kind is None or number is None:
                continue
            label = f"{kind} {number}"
            if not re.search(rf"{re.escape(label)}(?![0-9])", non_caption_text):
                issues.append(
                    {
                        "code": "CAPTION_NOT_REFERENCED",
                        "message": f"正文未引用 {label}（{caption}）",
                    }
                )
            if numbering == "global" and "-" in number:
                issues.append(
                    {
                        "code": "NUMBERING_STYLE",
                        "message": f"{label} 使用了按章编号，要求连续编号",
                    }
                )
        if numbering == "global":
            for kind in ("图", "表"):
                nums = []
                for caption in captions:
                    k, n = _parse_caption(caption)
                    if k == kind and n and "-" not in n:
                        nums.append(int(n))
                if nums and sorted(nums) != list(range(1, len(nums) + 1)):
                    issues.append(
                        {
                            "code": "NUMBERING_SEQUENCE",
                            "message": f"{kind}的连续编号不完整：{sorted(nums)}",
                        }
                    )

        figure_count = sum(1 for block in sections if block.get("type") == "figure")
        if len(doc.inline_shapes) != figure_count:
            issues.append(
                {
                    "code": "FIGURE_COUNT",
                    "message": f"文档图片数 {len(doc.inline_shapes)}，报告中 figure 块 {figure_count}",
                }
            )
        table_count = sum(1 for block in sections if block.get("type") == "table")
        if len(doc.tables) < table_count:
            issues.append(
                {
                    "code": "TABLE_COUNT",
                    "message": f"文档表格数 {len(doc.tables)}，少于报告 table 块 {table_count}",
                }
            )
        elif len(doc.tables) > table_count + 1:
            warnings.append(
                {
                    "code": "TABLE_COUNT_EXTRA",
                    "message": f"文档表格数 {len(doc.tables)}，多于 table 块加封面表",
                }
            )

    return {
        "ok": not issues,
        "docx": str(docx),
        "pages": pages,
        "body_pages": body_pages,
        "cover_pages": cover_pages,
        "page_count_source": page_source,
        "numbering": numbering,
        "issues": issues,
        "warnings": warnings,
    }


def _parse_caption(caption: str) -> tuple[str | None, str | None]:
    match = re.match(r"^\s*(图|表)\s*(\d+(?:-\d+)?)", caption)
    if not match:
        return None, None
    return match.group(1), match.group(2)
