"""Tests for the sanitized full-length smart-car example."""
from __future__ import annotations

import json
import shutil
import unittest
import uuid
from contextlib import contextmanager
from pathlib import Path

from docx import Document

from labreport import build_from_spec
from labreport.spec import load_spec

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / "examples" / "smartcar"
SPEC_PATH = EXAMPLE / "report.toml"
FORBIDDEN = ("课程设计封面及要求", "C:\\Users\\")


@contextmanager
def temp_workspace():
    path = Path.cwd() / f".labreport-test-{uuid.uuid4().hex}"
    path.mkdir()
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)


class SmartCarExampleTests(unittest.TestCase):
    def test_spec_is_self_contained_and_sanitized(self) -> None:
        spec = load_spec(SPEC_PATH)
        self.assertNotIn("cover", spec)  # Uses LabReport's generic cover.
        self.assertEqual(spec["meta"]["student_name"], "示例学生")
        self.assertEqual(spec["meta"]["school_name"], "示例大学")

        sections = spec["sections"]
        self.assertEqual(len(sections), 174)
        self.assertEqual(sum(b["type"] == "table" for b in sections), 19)
        figures = [b for b in sections if b["type"] == "figure"]
        self.assertEqual(len(figures), 10)

        for block in figures:
            rel = Path(block["path"])
            self.assertFalse(rel.is_absolute())
            self.assertNotIn("..", rel.parts)
            self.assertTrue((EXAMPLE / rel).is_file(), block["path"])

        serialized = SPEC_PATH.read_text(encoding="utf-8") + json.dumps(
            spec, ensure_ascii=False
        )
        for token in FORBIDDEN:
            self.assertNotIn(token.lower(), serialized.lower())
        self.assertIn("192.168.1.100", serialized)

    def test_builds_docx_with_generic_cover_and_all_assets(self) -> None:
        spec = load_spec(SPEC_PATH)
        with temp_workspace() as tmp:
            out = tmp / "smartcar.docx"
            result = build_from_spec(SPEC_PATH, output=out)
            self.assertEqual(result.docx, out)
            self.assertIsNone(result.pdf)
            self.assertEqual(result.missing_placeholders, set())
            self.assertTrue(out.is_file())

            doc = Document(out)
            expected_figures = sum(b["type"] == "figure" for b in spec["sections"])
            expected_tables = sum(b["type"] == "table" for b in spec["sections"])
            self.assertEqual(len(doc.inline_shapes), expected_figures)
            # Default build has no cover page (and thus no cover fields table).
            self.assertEqual(len(doc.tables), expected_tables)
            self.assertEqual(doc.core_properties.title, spec["meta"]["report_title"])
            self.assertEqual(doc.core_properties.author, "示例学生")

            texts = [p.text for p in doc.paragraphs]
            self.assertIn("1  系统平台设计概述", texts)
            for table in doc.tables:
                for row in table.rows:
                    texts.extend(cell.text for cell in row.cells)
            for token in FORBIDDEN:
                self.assertNotIn(token.lower(), "\n".join(texts).lower())


if __name__ == "__main__":
    unittest.main()
