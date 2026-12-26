"""Optional DOCX → PDF export through a local LibreOffice installation."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path


def find_soffice() -> str | None:
    """Return a usable ``soffice`` executable, or ``None``."""
    for env_name in ("SOFFICE", "LIBREOFFICE"):
        value = os.environ.get(env_name)
        if value:
            return value
    for name in ("soffice", "libreoffice"):
        found = shutil.which(name)
        if found:
            return found

    candidates: list[str] = []
    if sys.platform.startswith("win"):
        candidates += [
            r"C:\Program Files\LibreOffice\program\soffice.exe",
            r"C:\Program Files (x86)\LibreOffice\program\soffice.exe",
        ]
    elif sys.platform == "darwin":
        candidates.append("/Applications/LibreOffice.app/Contents/MacOS/soffice")
    else:
        candidates += [
            "/usr/bin/soffice",
            "/usr/bin/libreoffice",
            "/usr/local/bin/soffice",
            "/snap/bin/libreoffice",
        ]
    for candidate in candidates:
        if Path(candidate).is_file():
            return candidate
    return None


def export_pdf(
    docx_path: str | Path,
    pdf_path: str | Path | None = None,
    *,
    timeout: int = 180,
) -> Path:
    """Convert *docx_path* to PDF with LibreOffice.

    PDF export is optional and intentionally has no Python library dependency:
    install LibreOffice separately, or add a CI step that does so.
    """
    docx = Path(docx_path).resolve()
    if not docx.is_file():
        raise FileNotFoundError(f"找不到 DOCX：{docx}")
    target = Path(pdf_path) if pdf_path is not None else docx.with_suffix(".pdf")
    target = target.resolve()
    target.parent.mkdir(parents=True, exist_ok=True)

    soffice = find_soffice()
    if not soffice:
        raise RuntimeError(
            "未找到 LibreOffice（soffice）。请安装 LibreOffice，或设置环境变量 "
            "SOFFICE 指向可执行文件，也可以直接用 Word 另存为 PDF。"
        )

    with tempfile.TemporaryDirectory(prefix="labreport-pdf-") as tmp:
        tmp_path = Path(tmp)
        result = subprocess.run(
            [
                soffice,
                "--headless",
                "--norestore",
                "--convert-to",
                "pdf",
                "--outdir",
                str(tmp_path),
                str(docx),
            ],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        produced = tmp_path / (docx.stem + ".pdf")
        if result.returncode != 0 or not produced.is_file():
            raise RuntimeError(
                "LibreOffice 导出 PDF 失败：\n"
                + (result.stderr or result.stdout or "（没有输出）").strip()
            )
        shutil.move(str(produced), str(target))
    return target
