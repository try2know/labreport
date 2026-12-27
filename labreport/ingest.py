"""Local, cache-first material ingestion for the draft pipeline.

Heavy parsers (PyMuPDF, python-docx, python-pptx) are imported lazily inside their
extractors. Text/Markdown/code ingestion and orchestration work with stdlib only.
Personal-info files are indexed locally but excluded from LLM context by default.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import tempfile
from collections import Counter
from pathlib import Path
from typing import Any

from .json_io import atomic_write_json, read_json
from .office_convert import convert_legacy, detect_office_format
from .retrieval import redact_private_text, retrieve_excerpts

EXTRACTOR_VERSION = 5
SKIP_DIR_NAMES = {
    ".git", ".hg", ".svn", "__pycache__", "node_modules", "venv", ".venv", "env",
    ".idea", ".vscode", "dist", "build", ".pytest_cache", ".mypy_cache", ".ruff_cache",
}
TEXT_EXTS = {".txt", ".md", ".markdown", ".csv", ".json"}
CODE_EXTS = {".py", ".c", ".h", ".cpp", ".hpp", ".java", ".js", ".ts", ".sql"}
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".bmp", ".webp", ".tif", ".tiff"}
EXEC_EXTS = {".exe", ".bat", ".cmd", ".ps1", ".sh", ".msi", ".dll", ".scr", ".vbs", ".jar"}


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def classify_roles(rel_path: str | Path) -> tuple[str, list[str]]:
    p = Path(str(rel_path).replace("\\", "/"))
    parts = [s.lower() for s in p.parts]
    stem = p.stem.lower()
    joined = "/".join(parts)
    suffix = p.suffix.lower()
    roles: list[str] = []

    def has(words: tuple[str, ...]) -> bool:
        return any(w in joined for w in words)

    is_template = has(("模板", "封面", "cover", "template"))
    is_task = has(("任务", "要求", "指导书", "实验说明", "任务书", "assignment", "instruction", "manual", "requirement"))
    is_rubric = has(("评分", "rubric", "打分", "扣分"))
    is_sample = has(("范文", "样例", "成品报告", "示例报告", "sample_report", "example_report"))

    if is_template:
        roles.append("template")
    if is_task:
        roles.append("task")
    if is_rubric:
        roles.append("rubric")
        if "task" not in roles:
            roles.append("task")
    if has(("个人信息", "学籍", "学号姓名", "personal_info", "student_info")):
        roles.append("personal")
    if is_sample:
        roles.append("sample")
    if has(("原始数据", "测量数据", "实验数据", "运行日志", "测试记录", "dataset", "raw_data")) or suffix in (".csv", ".json"):
        roles.append("data")
    if suffix in CODE_EXTS or has(("源码", "代码", "源代码", "src/")):
        roles.append("code")
    if has(("课件", "讲义", "教材", "ppt", "lecture", "slide", "reference")) or suffix == ".pptx":
        roles.append("reference")

    if not roles:
        roles = ["unknown"]
    # Deterministic priority for filtering; multi-label roles are all retained.
    for pref in ("template", "sample", "rubric", "personal", "task", "data", "code", "reference", "unknown"):
        if pref in roles:
            primary = pref
            break
    else:
        primary = roles[0]
    # Keep canonical order without duplicates.
    ordered = [r for r in ("template", "task", "rubric", "personal", "sample", "data", "code", "reference", "unknown") if r in roles]
    return primary, ordered


def _read_text_file(path: Path, max_chars: int) -> str:
    raw = path.read_bytes()[: max_chars * 4 + 16]
    for enc in ("utf-8-sig", "gb18030"):
        try:
            text = raw.decode(enc)
            return text[:max_chars]
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")[:max_chars]


def _find_tesseract() -> str | None:
    return shutil.which("tesseract")


_RAPID_OCR_ENGINE: Any = None
_RAPID_OCR_TRIED = False
_RAPID_OCR_ERROR = ""


def _get_rapid_ocr() -> Any | None:
    """Lazily create a process-wide RapidOCR engine (models bundled in the package)."""
    global _RAPID_OCR_ENGINE, _RAPID_OCR_TRIED, _RAPID_OCR_ERROR
    if _RAPID_OCR_ENGINE is not None:
        return _RAPID_OCR_ENGINE
    if _RAPID_OCR_TRIED:
        return None
    _RAPID_OCR_TRIED = True
    try:
        from rapidocr import RapidOCR

        _RAPID_OCR_ENGINE = RapidOCR()
        return _RAPID_OCR_ENGINE
    except Exception as exc:
        _RAPID_OCR_ERROR = str(exc)[:160]
        return None


def ocr_backend_status() -> list[dict[str, Any]]:
    """Availability info for doctor / diagnostics without loading models."""
    import importlib.util

    rapid_ready = (
        importlib.util.find_spec("rapidocr") is not None
        and importlib.util.find_spec("onnxruntime") is not None
    )
    tess = _find_tesseract()
    return [
        {
            "id": "rapidocr",
            "label": "RapidOCR（内置中英文 ONNX 模型）",
            "available": rapid_ready,
            "detail": "已安装（纯本地 CPU 运行）" if rapid_ready else "未安装（pip install -e \".[ocr]\"）",
        },
        {
            "id": "tesseract",
            "label": "Tesseract OCR",
            "available": bool(tess),
            "detail": tess or "未在 PATH 检测到 tesseract（可选外部程序）",
        },
    ]


def _run_rapid(image_bytes: bytes) -> tuple[str, str | None]:
    engine = _get_rapid_ocr()
    if engine is None:
        return "", f"RapidOCR 不可用：{_RAPID_OCR_ERROR or '未安装 rapidocr'}"
    try:
        import cv2
        import numpy as np

        arr = np.frombuffer(image_bytes, dtype=np.uint8)
        img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
        if img is None:
            return "", "RapidOCR 无法解码页面图像"
        result = engine(img)
        txts = list(getattr(result, "txts", None) or [])
        return "\n".join(str(t).strip() for t in txts if str(t).strip()), None
    except Exception as exc:
        return "", f"RapidOCR 识别失败：{str(exc)[:200]}"


def _ocr_page_image(image_bytes: bytes, lang: str, backend: str = "auto") -> tuple[str, str | None, str | None]:
    """Run local OCR; return (text, error, engine_used). Preference order depends on backend."""
    if backend not in ("auto", "rapidocr", "tesseract"):
        raise ValueError(f"不支持的 ocr_backend：{backend}（可选 auto、rapidocr、tesseract）")
    order = {
        "auto": ["rapidocr", "tesseract"],
        "rapidocr": ["rapidocr", "tesseract"],
        "tesseract": ["tesseract", "rapidocr"],
    }[backend]
    errors: list[str] = []
    for name in order:
        if name == "rapidocr":
            if _get_rapid_ocr() is None:
                reason = _RAPID_OCR_ERROR or "可安装 rapidocr"
                errors.append(f"RapidOCR 不可用（{reason}；可尝试 pip install -e \".[ocr]\"）")
                continue
            text, err = _run_rapid(image_bytes)
        else:
            tess = _find_tesseract()
            if not tess:
                continue
            text, err = _run_tesseract(image_bytes, tess, lang)
        non_ws = len(re.sub(r"\s+", "", text or ""))
        if non_ws >= 20:
            return text, None, name
        errors.append(f"{name}：{err or '识别出的文字过少'}")
    if not errors:
        errors.append("未检测到可用的本地 OCR 后端（可安装 RapidOCR：pip install -e \".[ocr]\"，或安装 Tesseract 及中文语言包）")
    return "", "；".join(errors[:4]), None


def _run_tesseract(image_bytes: bytes, tesseract: str, lang: str) -> tuple[str, str | None]:
    with tempfile.TemporaryDirectory(prefix="lr_ocr_") as td:
        img = Path(td) / "page.png"
        img.write_bytes(image_bytes)
        try:
            proc = subprocess.run(
                [tesseract, str(img), "stdout", "-l", lang, "--psm", "6"],
                capture_output=True,
                timeout=60,
                check=False,
            )
        except Exception as exc:
            return "", f"OCR 执行失败：{exc}"
        if proc.returncode != 0:
            err = proc.stderr.decode("utf-8", errors="replace").strip()[:240]
            return "", f"OCR 返回非零状态：{err}"
        return proc.stdout.decode("utf-8", errors="replace").strip(), None


def _chunks(text: str, size: int = 4000) -> list[str]:
    text = text.strip()
    if not text:
        return []
    chunks = []
    while text:
        piece = text[:size]
        if len(text) > size:
            cut = max(piece.rfind("\n\n"), piece.rfind("\n"), piece.rfind("。"))
            if cut > size // 2:
                piece = text[: cut + 1]
        chunks.append(piece.strip())
        text = text[len(piece) :].strip()
    return [c for c in chunks if c]


def _split_text_blocks(text: str, ext: str, max_chars: int) -> list[dict[str, Any]]:
    """Split text/code into retrieval-sized chunks instead of one giant block."""
    text = text[:max_chars].replace("\r\n", "\n")
    blocks: list[dict[str, Any]] = []
    if ext in (".md", ".markdown"):
        buf: list[str] = []
        code_buf: list[str] | None = None

        def flush_para() -> None:
            nonlocal buf
            body = "\n".join(buf).strip()
            buf = []
            for piece in _chunks(body, 3000):
                blocks.append({"kind": "paragraph", "text": piece, "page": None, "extraction": "text"})

        for line in text.splitlines():
            stripped = line.strip()
            if stripped.startswith("```"):
                if code_buf is None:
                    flush_para()
                    code_buf = []
                else:
                    code_text = "\n".join(code_buf).strip()
                    if code_text:
                        blocks.append({"kind": "code", "text": code_text[:4000], "page": None, "extraction": "text"})
                    code_buf = None
                continue
            if code_buf is not None:
                code_buf.append(line)
                continue
            m = re.match(r"^(#{1,6})\s+(.+)$", stripped)
            if m:
                flush_para()
                level = min(3, len(m.group(1)))
                blocks.append({"kind": "heading", "text": m.group(2).strip(), "heading_level": level, "page": None, "extraction": "text"})
            elif not stripped:
                flush_para()
            else:
                buf.append(line)
        flush_para()
        if code_buf:
            blocks.append({"kind": "code", "text": "\n".join(code_buf)[:4000], "page": None, "extraction": "text"})
        return [b for b in blocks if b["text"]]

    for piece in _chunks(text, 3000):
        blocks.append({"kind": "paragraph", "text": piece, "page": None, "extraction": "text"})
    return blocks


def _xml_text(element, parent_map: dict | None = None) -> str:
    from docx.oxml.ns import qn

    if parent_map is None:
        parent_map = {child: parent for parent in element.iter() for child in parent}
    del_tag = qn("w:del")
    t_tags = {qn("w:t"), "{http://schemas.openxmlformats.org/officeDocument/2006/math}t"}
    parts: list[str] = []
    for node in element.iter():
        if node.tag in (qn("w:t"), "{http://schemas.openxmlformats.org/officeDocument/2006/math}t") or node.tag in t_tags:
            ancestor = parent_map.get(node)
            skip = False
            while ancestor is not None and ancestor is not element:
                if ancestor.tag == del_tag:
                    skip = True
                    break
                ancestor = parent_map.get(ancestor)
            if not skip and node.text:
                parts.append(node.text)
        elif node.tag == qn("w:tab"):
            parts.append("\t")
        elif node.tag in (qn("w:br"), qn("w:cr")):
            parts.append("\n")
    return "".join(parts).strip()


_CAPTION_RE = re.compile(r"^\s*(图|表|Figure|Fig\.?|附图)\s*[\d一二三四五六七八九十A-Za-z]")
_VML_IMAGEDATA = "{urn:schemas-microsoft-com:vml}imagedata"
_DRAWING_BLIP = "{http://schemas.openxmlformats.org/drawingml/2006/main}blip"
_REL_ID = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"
_REL_EMBED = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}embed"


def _docx_image_rids(paragraph_element) -> list[str]:
    """Return image relationship ids from DrawingML (w:drawing) or legacy VML (w:pict)."""
    rids: list[str] = []
    for node in paragraph_element.iter():
        if node.tag == _VML_IMAGEDATA:
            rid = node.get(_REL_ID)
            if rid:
                rids.append(rid)
        elif node.tag == _DRAWING_BLIP:
            rid = node.get(_REL_EMBED)
            if rid:
                rids.append(rid)
    return rids


def _pick_caption(own_text: str, next_text: str) -> str:
    for candidate in (next_text, own_text):
        text = re.sub(r"\s+", " ", str(candidate or "")).strip()
        if text and len(text) <= 80 and _CAPTION_RE.match(text):
            return text
    if next_text and len(next_text.strip()) <= 60 and "图" in next_text.strip()[:4]:
        return re.sub(r"\s+", " ", next_text).strip()
    return ""


def _extract_docx(path: Path, max_chars: int) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    from docx import Document
    from docx.oxml.ns import qn
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    doc = Document(str(path))
    blocks: list[dict[str, Any]] = []
    image_refs: list[dict[str, Any]] = []
    remaining = max_chars
    children = list(doc.element.body.iterchildren())
    for index, child in enumerate(children):
        if remaining <= 0:
            break
        if child.tag == qn("w:p"):
            text = _xml_text(child)[:remaining]
            if text:
                style_name = ""
                try:
                    style_name = Paragraph(child, doc).style.name or ""
                except Exception:
                    pass
                m = re.search(r"(?:heading|标题)\s*([1-9])", style_name, re.I)
                kind = "heading" if m else ("code" if "code" in style_name.lower() or "代码" in style_name else "paragraph")
                block: dict[str, Any] = {"kind": kind, "text": text, "page": None, "extraction": "docx"}
                if m:
                    block["heading_level"] = min(3, int(m.group(1)))
                blocks.append(block)
                remaining -= len(text)
            rids = _docx_image_rids(child)
            if rids:
                next_texts: list[str] = []
                for following in children[index + 1 : index + 8]:
                    if following.tag == qn("w:p"):
                        candidate = _xml_text(following).strip()
                        if candidate:
                            next_texts.append(candidate)
                            if len(next_texts) >= 2:
                                break
                    elif following.tag == qn("w:tbl"):
                        break
                next_text = next_texts[0] if next_texts else ""
                prev_text = ""
                for prev_block in reversed(blocks):
                    if str(prev_block.get("text", "")).strip():
                        prev_text = str(prev_block["text"]).strip()
                        break
                caption = _pick_caption(text, next_text)
                # If the immediate next paragraph is the caption, keep reading past it
                # so the figure still carries the following body text as context.
                normalized_next = re.sub(r"\s+", " ", next_text).strip()
                if caption and caption == normalized_next:
                    after_text = next_texts[1] if len(next_texts) > 1 else ""
                else:
                    after_text = next_text
                for rid in rids:
                    try:
                        part = doc.part.rels[rid].target_part
                        media_name = Path(str(part.partname)).name
                    except Exception:
                        continue
                    image_refs.append({
                        "media_name": media_name,
                        "block_anchor": len(blocks),
                        "caption": caption,
                        "context_before": prev_text[-300:],
                        "context_after": after_text[:300],
                    })
        elif child.tag == qn("w:tbl"):
            table = Table(child, doc)
            rows: list[list[str]] = []
            for row in table.rows:
                cells: list[str] = []
                seen_tc = set()
                for cell in row.cells:
                    key = id(cell._tc)
                    if key in seen_tc:
                        continue
                    seen_tc.add(key)
                    cells.append(re.sub(r"\s*\n\s*", " / ", cell.text.strip()))
                if any(cells):
                    rows.append(cells)
            text = "\n".join(" | ".join(r) for r in rows)
            if text and remaining > 0:
                text = text[:remaining]
                blocks.append({"kind": "table", "text": text, "data": rows, "page": None, "extraction": "docx"})
                remaining -= len(text)
    return blocks, image_refs


def _extract_pdf(path: Path, max_chars: int, workdir: Path, enable_ocr: bool, ocr_lang: str, ocr_backend: str = "auto") -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    try:
        import pymupdf as fitz  # type: ignore
    except ImportError:
        try:
            import fitz  # type: ignore
        except ImportError as exc:
            raise RuntimeError(
                f"读取 PDF 需要可选依赖 PyMuPDF：pip install -e \".[pdf]\"（文件：{path.name}）"
            ) from exc
    blocks: list[dict[str, Any]] = []
    unresolved: list[dict[str, Any]] = []
    remaining = max_chars
    doc = fitz.open(str(path))
    try:
        for page_no, page in enumerate(doc, start=1):
            if remaining <= 0:
                break
            text = str(page.get_text("text", sort=True) or "").strip()
            non_ws = len(re.sub(r"\s+", "", text))
            extraction = "pdf_text"
            ocr_engine = None
            ocr_error = None
            if non_ws < 40 and enable_ocr:
                pix = page.get_pixmap(dpi=200, alpha=False)
                ocr_text, ocr_error, engine_used = _ocr_page_image(pix.tobytes("png"), ocr_lang, ocr_backend)
                if len(re.sub(r"\s+", "", ocr_text)) >= 20:
                    text = (text + "\n" + ocr_text).strip()
                    non_ws = len(re.sub(r"\s+", "", text))
                    extraction = "ocr"
                    ocr_engine = engine_used
            if non_ws < 25:
                unresolved.append({"page": page_no, "non_whitespace_chars": non_ws, "reason": ocr_error or "文字过少或 OCR 未识别出有效文本"})
                if text:
                    for chunk in _chunks(text[: min(remaining, 1200)], 1200):
                        block: dict[str, Any] = {"kind": "paragraph", "text": chunk, "page": page_no, "extraction": extraction}
                        if ocr_engine:
                            block["ocr_engine"] = ocr_engine
                        blocks.append(block)
                        remaining -= len(chunk)
                continue
            for chunk in _chunks(text[:remaining], 4000):
                block = {"kind": "paragraph", "text": chunk, "page": page_no, "extraction": extraction}
                if ocr_engine:
                    block["ocr_engine"] = ocr_engine
                blocks.append(block)
                remaining -= len(chunk)
    finally:
        doc.close()
    return blocks, unresolved


def _extract_pptx(path: Path, max_chars: int) -> list[dict[str, Any]]:
    try:
        from pptx import Presentation  # type: ignore
    except ImportError as exc:
        raise RuntimeError(f"读取 PPTX 需要可选依赖：pip install -e \".[pptx]\"（文件：{path.name}）") from exc
    prs = Presentation(str(path))
    blocks = []
    remaining = max_chars
    for slide_no, slide in enumerate(prs.slides, start=1):
        texts = []
        for shape in slide.shapes:
            if getattr(shape, "has_text_frame", False):
                t = shape.text.strip()
                if t:
                    texts.append(t)
            if getattr(shape, "has_table", False):
                for row in shape.table.rows:
                    texts.append(" | ".join(c.text.strip().replace("\n", " ") for c in row.cells))
        text = "\n".join(texts)[:remaining]
        if text:
            blocks.append({"kind": "paragraph", "text": text, "page": None, "slide": slide_no, "extraction": "pptx"})
            remaining -= len(text)
    return blocks


def _extract_pdf_images(path: Path) -> list[dict[str, Any]]:
    """Extract embedded page images with page text as context (best-effort)."""
    try:
        import pymupdf as fitz  # type: ignore
    except ImportError:
        try:
            import fitz  # type: ignore
        except ImportError:
            return []
    refs: list[dict[str, Any]] = []
    doc = fitz.open(str(path))
    try:
        for page_no, page in enumerate(doc, start=1):
            if len(refs) >= 120:
                break
            text = re.sub(r"\s+", " ", str(page.get_text("text", sort=True) or "")).strip()
            seen_xrefs = set()
            for info in page.get_images(full=True):
                xref = info[0]
                if xref in seen_xrefs:
                    continue
                seen_xrefs.add(xref)
                try:
                    img = doc.extract_image(xref)
                except Exception:
                    continue
                data = img.get("image")
                if not data:
                    continue
                refs.append({
                    "data": data,
                    "media_name": f"page{page_no}_x{xref}.{img.get('ext', 'png')}",
                    "page": page_no,
                    "caption": "",
                    "context_before": text[:300],
                    "context_after": "",
                    "block_anchor": None,
                })
    finally:
        doc.close()
    return refs


def _extract_pptx_images(path: Path) -> list[dict[str, Any]]:
    try:
        from pptx import Presentation  # type: ignore
        from pptx.enum.shapes import MSO_SHAPE_TYPE  # type: ignore
    except ImportError:
        return []
    prs = Presentation(str(path))
    refs: list[dict[str, Any]] = []
    for slide_no, slide in enumerate(prs.slides, start=1):
        texts = [
            shape.text.strip()
            for shape in slide.shapes
            if getattr(shape, "has_text_frame", False) and shape.text.strip()
        ]
        context = " ".join(texts)[:300]
        for shape in slide.shapes:
            if getattr(shape, "shape_type", None) != MSO_SHAPE_TYPE.PICTURE:
                continue
            try:
                image = shape.image
                data = image.blob
                ext = image.ext or "png"
            except Exception:
                continue
            refs.append({
                "data": data,
                "media_name": f"slide{slide_no}_{len(refs) + 1}.{ext}",
                "page": slide_no,
                "caption": "",
                "context_before": context,
                "context_after": "",
                "block_anchor": None,
            })
    return refs


def _iter_input_files(input_path: Path, workdir: Path) -> tuple[list[Path], list[dict[str, str]]]:
    skipped: list[dict[str, str]] = []
    files: list[Path] = []
    workdir_resolved = workdir.resolve()
    if input_path.is_file():
        return [input_path], skipped

    for root, dirs, names in os.walk(input_path):
        root_p = Path(root)
        kept_dirs = []
        for d in sorted(dirs):
            candidate = (root_p / d).resolve()
            if d in SKIP_DIR_NAMES or d.startswith(".labreport") or candidate == workdir_resolved:
                continue
            try:
                candidate.relative_to(workdir_resolved)
                # The workdir itself and any of its children are cache/output, not source material.
                continue
            except ValueError:
                pass
            kept_dirs.append(d)
        dirs[:] = kept_dirs
        for name in sorted(names):
            p = root_p / name
            rel = p.relative_to(input_path)
            ext = p.suffix.lower()
            if ext in EXEC_EXTS:
                skipped.append({"file": str(rel), "reason": "可执行或脚本文件不自动读取"})
            elif ext in {".doc", ".ppt"}:
                files.append(p)
            elif ext in TEXT_EXTS | CODE_EXTS | IMAGE_EXTS | {".pdf", ".docx", ".pptx"}:
                files.append(p)
            elif not name.startswith("~$"):
                skipped.append({"file": str(rel), "reason": f"暂不支持的扩展名 {ext or '(无)'}"})
    return sorted(files), skipped


def _extract_one(path: Path, input_root: Path, workdir: Path, enable_ocr: bool, ocr_lang: str, max_chars: int, effective_ext: str | None = None, ocr_backend: str = "auto") -> tuple[str, list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], str | None]:
    """Return (sha, raw_blocks, unresolved, raw_images, skip_reason)."""
    sha = _sha256_file(path)
    cache_identity = json.dumps(
        {"sha": sha, "version": EXTRACTOR_VERSION, "ocr": enable_ocr, "lang": ocr_lang if enable_ocr else "", "max": max_chars, "ocr_backend": ocr_backend if enable_ocr else ""},
        sort_keys=True,
    )
    cache_key = hashlib.sha256(cache_identity.encode("utf-8")).hexdigest()[:32]
    cache_file = workdir / "cache" / "extracted" / f"{cache_key}.json"
    ext = (effective_ext or path.suffix).lower()
    raw_images: list[dict[str, Any]] = []

    if ext in IMAGE_EXTS:
        return sha, [], [], [], None

    cached = None
    if cache_file.is_file():
        try:
            candidate = read_json(cache_file)
            if candidate.get("sha256") == sha and candidate.get("version") == EXTRACTOR_VERSION:
                cached = candidate
        except Exception:
            cached = None

    if cached is None:
        if ext in TEXT_EXTS | CODE_EXTS:
            text = _read_text_file(path, max_chars)
            if ext in CODE_EXTS:
                raw_blocks = [{"kind": "code", "text": c, "page": None, "extraction": "text"} for c in _chunks(text, 3000)]
            else:
                raw_blocks = _split_text_blocks(text, ext, max_chars)
            unresolved = []
        elif ext == ".docx":
            raw_blocks, raw_images = _extract_docx(path, max_chars)
            unresolved = []
        elif ext == ".pdf":
            raw_blocks, unresolved = _extract_pdf(path, max_chars, workdir, enable_ocr, ocr_lang, ocr_backend)
        elif ext == ".pptx":
            raw_blocks = _extract_pptx(path, max_chars)
            unresolved = []
        elif ext in (".doc", ".ppt"):
            return sha, [], [], [], "老格式 .doc/.ppt 需要先由 ingest 调用本机 Office 转换"
        else:
            return sha, [], [], [], f"不支持的输入格式 {ext}"

        cache_payload = {
            "sha256": sha,
            "version": EXTRACTOR_VERSION,
            "blocks": raw_blocks,
            "unresolved": unresolved,
            "image_refs": raw_images,
        }
        atomic_write_json(cache_file, cache_payload)
    else:
        raw_blocks = cached["blocks"]
        unresolved = cached["unresolved"]
        raw_images = cached.get("image_refs", [])

    return sha, raw_blocks, unresolved, raw_images, None


def _save_assets(raw_buckets: list[dict[str, Any]], workdir: Path) -> list[dict[str, Any]]:
    from PIL import Image

    merged: dict[str, dict[str, Any]] = {}
    for position, b in enumerate(raw_buckets):
        h = b["hash"]
        slot = merged.setdefault(
            h,
            {
                "bytes": b["bytes"],
                "standalone": b.get("standalone", False),
                "locations": [],
                "pages": set(),
                "occurrences": [],
                "roles": set(),
                "order": b.get("order", position),
            },
        )
        slot["order"] = min(slot["order"], b.get("order", position))
        slot["locations"].extend(b.get("locations", []))
        slot["pages"].update(b.get("pages", []))
        slot["standalone"] = slot["standalone"] or b.get("standalone", False)
        slot["roles"].update(b.get("roles", []))
        for occ in b.get("occurrences", []):
            if occ not in slot["occurrences"]:
                slot["occurrences"].append(occ)
        slot["locations"] = list(dict.fromkeys(slot["locations"]))[:8]

    assets = []
    asset_dir = workdir / "assets"
    asset_dir.mkdir(parents=True, exist_ok=True)
    for stale in asset_dir.glob("asset_*.png"):
        try:
            stale.unlink()
        except OSError:
            pass
    for sha, info in sorted(merged.items(), key=lambda kv: kv[1]["order"]):
        pages = info["pages"]
        if not info["standalone"] and len(pages) >= 5:
            continue  # likely page-header logo / repeated watermark
        occurrences = info["occurrences"]
        first_occ = occurrences[0] if occurrences else {}
        caption = next((str(o.get("caption", "")) for o in occurrences if o.get("caption")), "")
        context_before = next((str(o.get("context_before", "")) for o in occurrences if o.get("context_before")), "")
        context_after = next((str(o.get("context_after", "")) for o in occurrences if o.get("context_after")), "")
        source = next((str(o.get("source", "")) for o in occurrences if o.get("source")), "")
        roles = sorted(info["roles"])
        public = not ({"personal", "sample"} & set(roles))
        try:
            with Image.open(io.BytesIO(info["bytes"])) as im:
                w, h = im.size
                if not info["standalone"] and (w < 110 or h < 80):
                    continue
                clean = im.convert("RGBA" if im.mode in ("RGBA", "LA", "P") else "RGB")
                # Ensure a solid RGB image for consistent Word embedding; alpha is kept as PNG where present.
                if clean.mode == "RGBA":
                    bg = Image.new("RGB", clean.size, (255, 255, 255))
                    bg.paste(clean, mask=clean.split()[-1])
                    clean = bg
                target = asset_dir / f"asset_{len(assets) + 1:03d}.png"
                tmp = asset_dir / f".tmp_{target.name}"
                clean.save(tmp, format="PNG")
                os.replace(tmp, target)
                assets.append({
                    "path": target.relative_to(workdir).as_posix(),
                    "width": w,
                    "height": h,
                    "sources": info["locations"][:4],
                    "content_sha256": sha[:16],
                    "roles": roles,
                    "public": public,
                    "source": source,
                    "page": first_occ.get("page"),
                    "caption": caption[:160],
                    "context_before": context_before[:300],
                    "context_after": context_after[:300],
                    "block_anchor": first_occ.get("block_anchor"),
                })
        except Exception:
            continue
    return assets


def _material_facts(files_meta: list[dict[str, Any]], all_blocks: list[dict[str, Any]]) -> dict[str, Any]:
    """Compact, redacted setup facts: data previews, code outline, template fields.

    Deterministic (0 LLM tokens) and bounded, so the agent does not have to open
    raw CSV/log/code/template files merely to learn parameters and environment.
    """
    data_files: list[dict[str, Any]] = []
    code_files: list[dict[str, Any]] = []
    template_fields: list[dict[str, Any]] = []
    for f in files_meta[:40]:
        roles = set(f.get("roles") or [])
        if {"personal", "sample"} & roles:
            continue
        fblocks = [b for b in all_blocks if b.get("source") == f["file"]]
        if not fblocks:
            continue
        text = "\n".join(str(b.get("text", "")) for b in fblocks).strip()
        if "data" in roles or f.get("primary_role") == "data":
            data_files.append({
                "file": f["file"],
                "lines": len([ln for ln in text.splitlines() if ln.strip()]),
                "preview": redact_private_text(text[:900]),
            })
        elif "code" in roles or f.get("primary_role") == "code":
            symbols: list[str] = []
            for m in re.finditer(
                r"^(?:async\s+)?def\s+([A-Za-z_][A-Za-z0-9_]*)|^class\s+([A-Za-z_][A-Za-z0-9_]*)",
                text,
                re.M,
            ):
                name = m.group(1) or m.group(2)
                if name and name not in symbols:
                    symbols.append(name)
            consts: list[str] = []
            for m in re.finditer(r"^([A-Z][A-Z0-9_]{2,})\s*=\s*(.{1,60})", text, re.M):
                item = f"{m.group(1)}={m.group(2).strip()}"
                if item not in consts:
                    consts.append(item)
            imports: list[str] = []
            for m in re.finditer(
                r"^(?:from\s+([A-Za-z0-9_.]+)\s+import|import\s+([A-Za-z0-9_., ]+))",
                text,
                re.M,
            ):
                item = (m.group(1) or m.group(2) or "").strip()
                if item and item not in imports:
                    imports.append(item[:80])
            code_files.append({
                "file": f["file"],
                "lines": len(text.splitlines()),
                "functions": symbols[:40],
                "constants": [redact_private_text(c) for c in consts[:15]],
                "imports": imports[:15],
                "preview": redact_private_text(text[:500]),
            })
        if "template" in roles:
            keys = sorted(set(re.findall(r"\{\{\s*([A-Za-z0-9_]+)\s*\}\}", text)))
            if keys:
                template_fields.append({"file": f["file"], "placeholder_keys": keys[:30]})
        probe = {"data": data_files, "code": code_files, "template": template_fields}
        if len(json.dumps(probe, ensure_ascii=False)) > 6000:
            break
    return {
        "data_previews": data_files[:8],
        "code_outline": code_files[:8],
        "template_fields": template_fields[:4],
    }


def ingest_workspace(
    input_dir: str | Path,
    workdir: str | Path,
    *,
    enable_ocr: bool = True,
    ocr_lang: str = "chi_sim+eng",
    max_file_chars: int = 200_000,
    brief_chars: int = 24_000,
    ocr_backend: str = "auto",
) -> dict[str, Any]:
    """Scan and extract local materials into a resumable workspace."""
    if ocr_backend not in ("auto", "rapidocr", "tesseract"):
        raise ValueError(f"不支持的 ocr_backend：{ocr_backend}（可选 auto、rapidocr、tesseract）")
    source = Path(input_dir).resolve()
    workdir = Path(workdir).resolve()
    if not source.exists():
        raise FileNotFoundError(f"材料路径不存在：{source}")
    workdir.mkdir(parents=True, exist_ok=True)
    (workdir / "cache").mkdir(exist_ok=True)

    paths, skipped = _iter_input_files(source, workdir)
    input_root = source if source.is_dir() else source.parent
    all_blocks: list[dict[str, Any]] = []
    files_meta = []
    unresolved_all = []
    raw_buckets: list[dict[str, Any]] = []
    bucket_order = 0

    def add_bucket(*, data: bytes, standalone: bool, location: str, roles: list[str], page: int | None = None, occurrence: dict[str, Any] | None = None) -> None:
        nonlocal bucket_order
        raw_buckets.append({
            "hash": hashlib.sha256(data).hexdigest(),
            "bytes": data,
            "standalone": standalone,
            "locations": [location],
            "pages": [page] if page is not None else [],
            "roles": list(roles),
            "order": bucket_order,
            "occurrences": [occurrence] if occurrence else [],
        })
        bucket_order += 1

    warnings: list[dict[str, Any]] = []
    for path in paths:
        rel = path.relative_to(input_root).as_posix()
        primary, roles = classify_roles(rel)
        original_sha = _sha256_file(path)
        orig_ext = path.suffix.lower()
        effective_path = path
        effective_ext = orig_ext
        conversion: dict[str, Any] | None = None
        format_note = ""
        if orig_ext in (".doc", ".ppt", ".docx", ".pptx"):
            detected = detect_office_format(path)
            if detected in ("docx", "pptx"):
                effective_ext = "." + detected
                if detected != orig_ext.lstrip("."):
                    format_note = f"文件实际为 .{detected} 格式（扩展名 {orig_ext} 不符），已按 .{detected} 解析"
            elif detected in ("doc", "ppt"):
                target = "docx" if detected == "doc" else "pptx"
                conversion = convert_legacy(path, target, workdir)
                if conversion["ok"]:
                    effective_path = Path(conversion["path"])
                    effective_ext = "." + target
                else:
                    warnings.append({"file": rel, "roles": roles, "type": "conversion_failed", "message": conversion["message"]})
                    files_meta.append({
                        "file": rel,
                        "sha256": original_sha,
                        "bytes": path.stat().st_size,
                        "primary_role": primary,
                        "roles": roles,
                        "local_only": "personal" in roles,
                        "block_count": 0,
                        "unresolved_pages": 0,
                        "note": conversion["message"],
                        "conversion": {"ok": False, "target_ext": target, "backend": None, "errors": conversion.get("errors", [])},
                    })
                    continue
        try:
            _sha, raw_blocks, unresolved, image_refs, note = _extract_one(
                effective_path, input_root, workdir, enable_ocr, ocr_lang, max_file_chars, effective_ext=effective_ext, ocr_backend=ocr_backend
            )
        except Exception as exc:
            message = f"解析 {path.name} 失败：{str(exc)[:300]}"
            warnings.append({"file": rel, "roles": roles, "type": "extract_failed", "message": message})
            files_meta.append({
                "file": rel,
                "sha256": original_sha,
                "bytes": path.stat().st_size,
                "primary_role": primary,
                "roles": roles,
                "local_only": "personal" in roles,
                "block_count": 0,
                "unresolved_pages": 0,
                "note": message,
            })
            continue
        if conversion and conversion.get("ok"):
            note = conversion.get("message") or note
            if not raw_blocks:
                warnings.append({
                    "file": rel,
                    "roles": roles,
                    "type": "converted_empty",
                    "message": f"{path.name} 已转换为 .{conversion['target_ext']}，但未解析出任何文本，可能为空白、损坏或纯图片文档；继续生成可能缺少该文件的内容。",
                })
        if format_note:
            note = format_note if not note else f"{note}；{format_note}"
        meta_entry: dict[str, Any] = {
            "file": rel,
            "sha256": original_sha,
            "bytes": path.stat().st_size,
            "primary_role": primary,
            "roles": roles,
            "local_only": "personal" in roles,
            "block_count": len(raw_blocks),
            "unresolved_pages": len(unresolved),
            "note": note,
        }
        if conversion:
            meta_entry["conversion"] = {
                "ok": bool(conversion.get("ok")),
                "target_ext": conversion.get("target_ext"),
                "backend": conversion.get("backend"),
                "backend_label": conversion.get("backend_label"),
                "cached": bool(conversion.get("cached")),
            }
        files_meta.append(meta_entry)
        for u in unresolved:
            unresolved_all.append({"file": rel, "roles": roles, **u})
        for b in raw_blocks:
            enriched = {
                **b,
                "id": f"blk_{len(all_blocks) + 1:05d}",
                "source": rel,
                "source_sha256": original_sha[:16],
                "primary_role": primary,
                "roles": roles,
            }
            all_blocks.append(enriched)
        # Collect images with their document position, caption and surrounding text.
        if effective_ext == ".docx":
            import zipfile
            try:
                with zipfile.ZipFile(effective_path) as zf:
                    media = {
                        Path(name).name: zf.read(name)
                        for name in zf.namelist()
                        if name.startswith("word/media/") and name.lower().endswith(tuple(IMAGE_EXTS))
                    }
            except Exception:
                media = {}
            for ref in image_refs:
                data = media.get(str(ref.get("media_name", "")))
                if not data:
                    continue
                add_bucket(
                    data=data,
                    standalone=False,
                    location=f"{rel} ({ref['media_name']})",
                    roles=roles,
                    occurrence={
                        "source": rel,
                        "page": None,
                        "caption": ref.get("caption", ""),
                        "context_before": ref.get("context_before", ""),
                        "context_after": ref.get("context_after", ""),
                        "block_anchor": ref.get("block_anchor"),
                    },
                )
        elif effective_ext == ".pdf":
            for ref in _extract_pdf_images(effective_path):
                add_bucket(
                    data=ref["data"],
                    standalone=False,
                    location=f"{rel} ({ref['media_name']})",
                    roles=roles,
                    page=ref.get("page"),
                    occurrence={
                        "source": rel,
                        "page": ref.get("page"),
                        "caption": ref.get("caption", ""),
                        "context_before": ref.get("context_before", ""),
                        "context_after": ref.get("context_after", ""),
                        "block_anchor": None,
                    },
                )
        elif effective_ext == ".pptx":
            for ref in _extract_pptx_images(effective_path):
                add_bucket(
                    data=ref["data"],
                    standalone=False,
                    location=f"{rel} ({ref['media_name']})",
                    roles=roles,
                    page=ref.get("page"),
                    occurrence={
                        "source": rel,
                        "page": ref.get("page"),
                        "caption": ref.get("caption", ""),
                        "context_before": ref.get("context_before", ""),
                        "context_after": ref.get("context_after", ""),
                        "block_anchor": None,
                    },
                )
        elif effective_ext in IMAGE_EXTS:
            data = path.read_bytes()
            add_bucket(
                data=data,
                standalone=True,
                location=rel,
                roles=roles,
                occurrence={
                    "source": rel,
                    "page": None,
                    "caption": "",
                    "context_before": "",
                    "context_after": "",
                    "block_anchor": None,
                },
            )

    assets = _save_assets(raw_buckets, workdir)
    atomic_write_json(workdir / "blocks.json", all_blocks)
    atomic_write_json(workdir / "assets.json", assets)
    manifest = {
        "version": 1,
        "source_root": str(source),
        "file_count": len(files_meta),
        "role_counts": dict(Counter(f["primary_role"] for f in files_meta)),
        "files": files_meta,
        "skipped_files": skipped,
        "unresolved_pages": unresolved_all,
        "warnings": warnings,
        "ocr_backend": ocr_backend if enable_ocr else "off",
        "asset_count": len(assets),
        "privacy_policy": "personal 角色文件与姓名/学号等字段不进入默认 AI 提示词；封面学籍信息只在本地合成时填入。",
    }
    atomic_write_json(workdir / "manifest.json", manifest)

    # Compact brief for local outline or the host Agent (never the full corpus).
    brief_candidates = [
        b for b in all_blocks
        if not ({"sample", "personal"} & set(b["roles"]))
        and not b["primary_role"] in ("data", "code")
    ]
    requirement_query = "实验 任务 要求 目的 原理 内容 步骤 结果 提交 格式 章节 图表 代码 评分 必须 应该 命名"
    excerpts = retrieve_excerpts(brief_candidates, requirement_query, char_budget=int(brief_chars * 0.78), top_k=45)
    format_lines = []
    for b in all_blocks:
        if {"sample", "personal"} & set(b["roles"]):
            continue
        for line in str(b.get("text", "")).splitlines():
            if re.search(r"(宋体|黑体|字号|磅|行距|页边距|行间距|字体|命名|提交格式|页数|字数)", line) and 6 <= len(line) <= 220:
                format_lines.append(f"{b['id']} {line.strip()}")
            if len(format_lines) >= 60:
                break
        if len(format_lines) >= 60:
            break
    # Content overview: document headings + short section labels per file, so an AI
    # planner can design a report format suited to the material itself when no
    # report template is provided (still compact; never the full corpus).
    content_overview: list[dict[str, Any]] = []
    for f in files_meta[:20]:
        if {"personal", "sample"} & set(f["roles"]) or f["primary_role"] in ("data", "code"):
            continue
        fblocks = [b for b in all_blocks if b.get("source") == f["file"]]
        if not fblocks:
            continue
        heads = [
            {"level": int(b.get("heading_level", 1)), "text": str(b.get("text", "")).strip()[:60]}
            for b in fblocks
            if b.get("kind") == "heading" and str(b.get("text", "")).strip()
        ][:30]
        labels: list[str] = []
        for b in fblocks:
            if b.get("kind") != "paragraph":
                continue
            text = re.sub(r"\s+", " ", str(b.get("text", ""))).strip()
            if not text or len(text) > 80:
                continue
            if (
                text.endswith(("：", ":"))
                or text.startswith(("【", "实验", "实训", "一、", "二、", "三、", "四、", "五、"))
                or re.match(r"^[0-9]+[、.．)）]", text)
            ):
                if text not in labels:
                    labels.append(text)
            if len(labels) >= 16:
                break
        if heads or labels:
            content_overview.append({"file": f["file"], "roles": f["roles"], "headings": heads, "section_labels": labels})
        if len(json.dumps(content_overview, ensure_ascii=False)) > 6000:
            break

    # Public figures with caption / nearby text, so the planner knows what visual
    # instructions exist (topology, wiring, CLI screenshots) even before per-section contexts.
    figure_overview: list[dict[str, Any]] = []
    for a in assets:
        if not a.get("public", True):
            continue
        desc = " ".join(p for p in (a.get("caption", ""), a.get("context_before", "")) if p).strip()
        if not desc:
            continue
        item = {
            "path": a["path"],
            "caption": redact_private_text(a.get("caption", ""))[:160],
            "context": redact_private_text(a.get("context_before") or a.get("context_after") or "")[:160],
            "source": redact_private_text(a.get("source", "")),
        }
        if a.get("page"):
            item["page"] = a["page"]
        figure_overview.append(item)
        if len(figure_overview) >= 40 or len(json.dumps(figure_overview, ensure_ascii=False)) > 4500:
            break

    material_facts = _material_facts(files_meta, all_blocks)
    brief = {
        "purpose": "供本地大纲或宿主 Agent 做规划；不包含完整语料。逐节材料在 contexts/<section_id>.compact.json（完整版 contexts/<section_id>.json）。",
        "source_file_count": len(files_meta),
        "file_roles": [{"file": f["file"], "roles": f["roles"]} for f in files_meta[:120]],
        "skipped_files": skipped[:30],
        "unresolved_source_pages": unresolved_all[:40],
        "format_and_submission_clues": format_lines[:60],
        "requirement_excerpts": excerpts,
        "content_overview": content_overview,
        "figure_overview": figure_overview,
        "material_facts": material_facts,
        "source_warnings": [
            {
                "file": redact_private_text(w["file"]),
                "type": w["type"],
                "message": redact_private_text(w["message"]),
            }
            for w in warnings[:30]
        ],
    }
    atomic_write_json(workdir / "brief.json", brief)

    student_file = workdir / "student.json"
    if not student_file.exists():
        atomic_write_json(student_file, {
            "cover": "",
            "student_name": "",
            "student_id": "",
            "class_name": "",
            "teacher_name": "",
            "course_code": "",
            "school_name": "",
        })
    asset_notes_file = workdir / "asset_notes.md"
    if not asset_notes_file.exists():
        lines = [
            "# 可选：逐行写 `assets/asset_001.png = 这张图展示的真实内容`，未注释的行才会进入提示词。",
            "# 文档内嵌图片已自动提取图注与上下文，无需重复填写；独立图片文件没有上下文时才需要在这里说明。",
        ]
        lines.extend(f"# {a['path']} = " for a in assets)
        asset_notes_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
    facts_file = workdir / "facts.md"
    if not facts_file.exists():
        facts_file.write_text(
            "# 在这里填写真实实验事实、参数、实测结果或禁止改动事项（纯本地文本，不参与脚本修改）。\n"
            "# 以 # 开头的行不会送入模型。宁可写清缺什么数据，也不要编造。\n\n",
            encoding="utf-8",
        )
    return {
        "workdir": workdir,
        "files": len(files_meta),
        "blocks": len(all_blocks),
        "assets": len(assets),
        "skipped": len(skipped),
        "unresolved_pages": len(unresolved_all),
        "warnings": len(warnings),
    }
