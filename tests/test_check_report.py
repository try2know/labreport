"""Tests for the post-build DOCX checker."""
from __future__ import annotations

import json
import shutil
import unittest
import uuid
from contextlib import contextmanager
from pathlib import Path

from labreport.check_report import check_report
from labreport.spec import build_from_spec


@contextmanager
def temp_workspace():
    path = Path.cwd() / f".labreport-test-{uuid.uuid4().hex}"
    path.mkdir()
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)


STYLE = {
    "body_size": 12.0,
    "body_line_spacing": 1.5,
    "body_first_line_indent": 24.0,
    "h1_size": 16.0,
    "h2_size": 14.0,
    "h3_size": 12.0,
}


class CheckReportTests(unittest.TestCase):
    def test_coverless_report_passes(self) -> None:
        with temp_workspace() as tmp:
            tmp_path = Path(tmp)
            spec = tmp_path / "report.json"
            spec.write_text(
                json.dumps(
                    {
                        "output": "report.docx",
                        "style": STYLE,
                        "sections": [
                            {"type": "h1", "text": "1 测试"},
                            {"type": "p", "text": "结果见表 1。"},
                            {
                                "type": "table",
                                "caption": "表 1 测试表",
                                "headers": ["A", "B"],
                                "rows": [["1", "2"]],
                            },
                        ],
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            result = build_from_spec(spec)
            checked = check_report(
                result.docx,
                spec_path=spec,
                cover_pages=0,
                page_count=1,
            )
            self.assertTrue(checked["ok"], checked)
            self.assertEqual(checked["body_pages"], 1)

    def test_missing_table_reference_is_reported(self) -> None:
        with temp_workspace() as tmp:
            tmp_path = Path(tmp)
            spec = tmp_path / "report.json"
            spec.write_text(
                json.dumps(
                    {
                        "output": "report.docx",
                        "style": STYLE,
                        "sections": [
                            {"type": "h1", "text": "1 测试"},
                            {"type": "p", "text": "这里没有引用表格。"},
                            {
                                "type": "table",
                                "caption": "表 1 测试表",
                                "headers": ["A", "B"],
                                "rows": [["1", "2"]],
                            },
                        ],
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            result = build_from_spec(spec)
            checked = check_report(
                result.docx,
                spec_path=spec,
                cover_pages=0,
                page_count=1,
            )
            self.assertFalse(checked["ok"])
            self.assertIn(
                "CAPTION_NOT_REFERENCED",
                {issue["code"] for issue in checked["issues"]},
            )


if __name__ == "__main__":
    unittest.main()
