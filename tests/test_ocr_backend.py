"""Tests for OCR backend selection and scanned PDF recognition with RapidOCR."""
from __future__ import annotations

import importlib.util
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from labreport import ingest as ingest_mod
from labreport.draft import DEFAULT_OUTLINE_TITLES
from labreport.ingest import ingest_workspace


class OcrBackendTests(unittest.TestCase):
    def test_default_outline_titles_are_five_generic_sections(self) -> None:
        self.assertEqual(
            DEFAULT_OUTLINE_TITLES,
            ("1 实验目的", "2 实验原理", "3 实验步骤", "4 结果分析", "5 总结心得"),
        )

    def test_auto_prefers_rapidocr_then_falls_back_to_tesseract(self) -> None:
        long_text = "实验目的：掌握双绞线的制作与测试，理解线序标准和测试方法"
        with patch.object(ingest_mod, "_get_rapid_ocr", return_value=object()), patch.object(
            ingest_mod, "_run_rapid", return_value=(long_text, None)
        ):
            text, err, engine = ingest_mod._ocr_page_image(b"png", "chi_sim+eng", "auto")
            self.assertIsNone(err)
            self.assertEqual(engine, "rapidocr")
            self.assertIn("双绞线", text)

        with patch.object(ingest_mod, "_get_rapid_ocr", return_value=object()), patch.object(
            ingest_mod, "_run_rapid", return_value=("", "rapid 识别失败")
        ), patch.object(ingest_mod, "_find_tesseract", return_value="/usr/bin/tesseract"), patch.object(
            ingest_mod, "_run_tesseract", return_value=(long_text, None)
        ):
            text, err, engine = ingest_mod._ocr_page_image(b"png", "chi_sim+eng", "auto")
            self.assertIsNone(err)
            self.assertEqual(engine, "tesseract")
            self.assertIn("线序标准", text)

    def test_no_backend_returns_informative_error(self) -> None:
        with patch.object(ingest_mod, "_get_rapid_ocr", return_value=None), patch.object(
            ingest_mod, "_RAPID_OCR_ERROR", "未安装"
        ), patch.object(ingest_mod, "_find_tesseract", return_value=None):
            text, err, engine = ingest_mod._ocr_page_image(b"png", "chi_sim+eng", "auto")
            self.assertEqual(text, "")
            self.assertIsNone(engine)
            self.assertIn("OCR", err or "")

    def test_invalid_ocr_backend_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ocr_bad_") as td:
            root = Path(td)
            (root / "a.txt").write_text("测试内容", encoding="utf-8")
            with self.assertRaises(ValueError):
                ingest_workspace(root, root / "work", enable_ocr=True, ocr_backend="unknown")

    def test_real_scanned_pdf_recognized_by_rapidocr(self) -> None:
        missing = [m for m in ("pymupdf", "rapidocr", "onnxruntime") if importlib.util.find_spec(m) is None]
        if missing:
            self.skipTest(f"缺少依赖：{', '.join(missing)}")
        import pymupdf

        with tempfile.TemporaryDirectory(prefix="ocr_pdf_") as td:
            root = Path(td)
            src = root / "materials"
            src.mkdir()
            # Render text to an image and embed it into a new PDF with NO text layer.
            src_doc = pymupdf.open()
            page = src_doc.new_page(width=595, height=842)
            page.insert_text((50, 100), "实验目的：掌握双绞线的制作与测试", fontname="china-s", fontsize=20)
            page.insert_text((50, 150), "标准线序包括橙白橙绿白蓝蓝白绿等颜色", fontname="china-s", fontsize=20)
            pix = page.get_pixmap(dpi=150, alpha=False)
            scan = pymupdf.open()
            scan_page = scan.new_page(width=595, height=842)
            scan_page.insert_image(scan_page.rect, stream=pix.tobytes("png"))
            pdf_path = src / "实验指导书.pdf"
            scan.save(pdf_path)
            scan.close()
            src_doc.close()

            work = root / "work"
            summary = ingest_workspace(src, work, enable_ocr=True, ocr_backend="rapidocr")
            self.assertEqual(summary["unresolved_pages"], 0)
            blocks = ingest_mod.read_json(work / "blocks.json")
            ocr_blocks = [b for b in blocks if b.get("extraction") == "ocr"]
            self.assertTrue(ocr_blocks)
            self.assertTrue(all(b.get("ocr_engine") == "rapidocr" for b in ocr_blocks))
            joined = "\n".join(b["text"] for b in ocr_blocks)
            self.assertIn("双绞线", joined)
            self.assertIn("实验目的", joined)
            # Since OCR resolved the page, task/rubric source gate must be clear.
            from labreport.draft import unresolved_source_issues

            self.assertEqual(unresolved_source_issues(work), [])


if __name__ == "__main__":
    unittest.main()
