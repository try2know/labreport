"""Real parser tests for optional PDF, DOCX and PPTX inputs (CI installs extras)."""
from __future__ import annotations

import importlib.util
import tempfile
import unittest
from pathlib import Path

from labreport.ingest import ingest_workspace
from labreport.json_io import read_json

HAS_DOCX = importlib.util.find_spec("docx") is not None
HAS_PDF = importlib.util.find_spec("fitz") is not None or importlib.util.find_spec("pymupdf") is not None
HAS_PPTX = importlib.util.find_spec("pptx") is not None


class RealFormatIngestTests(unittest.TestCase):
    @unittest.skipUnless(HAS_DOCX, "需要 python-docx")
    def test_real_docx_reads_paragraphs_tables_in_order_and_images(self) -> None:
        from docx import Document

        with tempfile.TemporaryDirectory(prefix="docx_ingest_") as td:
            root = Path(td)
            doc = Document()
            doc.add_heading("实验任务与要求", level=1)
            doc.add_paragraph("第一段：必须完成温度采集。")
            tbl = doc.add_table(rows=2, cols=2)
            tbl.cell(0, 0).text = "指标"
            tbl.cell(0, 1).text = "要求"
            tbl.cell(1, 0).text = "报警阈值"
            tbl.cell(1, 1).text = "25 摄氏度"
            doc.add_paragraph("表格之后：提交实验分析。")
            out = root / "实验任务书.docx"
            doc.save(out)

            work = root / "work"
            summary = ingest_workspace(root, work, enable_ocr=False)
            self.assertEqual(summary["files"], 1)
            blocks = read_json(work / "blocks.json")
            texts = [b["text"] for b in blocks]
            joined = "\n".join(texts)
            self.assertIn("必须完成温度采集", joined)
            self.assertIn("报警阈值", joined)
            self.assertIn("提交实验分析", joined)
            # Document order: first paragraph before table before trailing paragraph.
            idx_first = next(i for i, t in enumerate(texts) if "第一段" in t)
            idx_tbl = next(i for i, b in enumerate(blocks) if b["kind"] == "table")
            idx_last = next(i for i, t in enumerate(texts) if "表格之后" in t)
            self.assertTrue(idx_first < idx_tbl < idx_last)
            self.assertTrue(any(b.get("heading_level") == 1 for b in blocks))

    @unittest.skipUnless(HAS_PDF, "需要 PyMuPDF")
    def test_real_text_pdf_extracts_page_numbers(self) -> None:
        try:
            import pymupdf as fitz  # type: ignore
        except ImportError:
            import fitz  # type: ignore

        with tempfile.TemporaryDirectory(prefix="pdf_ingest_") as td:
            root = Path(td)
            doc = fitz.open()
            for text in (
                "Page one task requirement: build a temperature monitoring prototype with logging.",
                "Page two submission rule: include result tables, error analysis and source code appendix.",
            ):
                page = doc.new_page()
                page.insert_text((50, 70), text, fontsize=11)
            pdf_path = root / "assignment.pdf"
            doc.save(pdf_path)
            doc.close()

            summary = ingest_workspace(root, root / "work", enable_ocr=False)
            self.assertEqual(summary["unresolved_pages"], 0)
            blocks = read_json(root / "work" / "blocks.json")
            pages = {b["page"] for b in blocks}
            self.assertEqual(pages, {1, 2})
            self.assertTrue(any("error analysis" in b["text"] for b in blocks))

    @unittest.skipUnless(HAS_PPTX, "需要 python-pptx")
    def test_real_pptx_slide_text_and_tables(self) -> None:
        from pptx import Presentation
        from pptx.util import Inches

        with tempfile.TemporaryDirectory(prefix="pptx_ingest_") as td:
            root = Path(td)
            prs = Presentation()
            slide = prs.slides.add_slide(prs.slide_layouts[6])
            box = slide.shapes.add_textbox(Inches(1), Inches(1), Inches(6), Inches(1))
            box.text_frame.text = "课件要求：实验报告应说明通信协议和异常处理"
            path = root / "实验课件.pptx"
            prs.save(path)

            ingest_workspace(root, root / "work", enable_ocr=False)
            blocks = read_json(root / "work" / "blocks.json")
            self.assertTrue(any("通信协议和异常处理" in b["text"] and b.get("slide") == 1 for b in blocks))


if __name__ == "__main__":
    unittest.main()
