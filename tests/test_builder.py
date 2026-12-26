"""Smoke tests for the DOCX builder and the spec loader."""
from __future__ import annotations

import io
import json
import shutil
import unittest
import uuid
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from pathlib import Path

from docx import Document
from docx.oxml.ns import qn
from PIL import Image

from labreport import Report, build_from_spec
from labreport.cli import main

META = {
    "report_title": "测试报告",
    "course_name": "测试课程",
    "course_code": "TEST-001",
    "student_name": "测试学生",
    "student_id": "2026000000",
    "class_name": "测试班级",
    "teacher_name": "测试教师",
    "submit_date": "2026 年 12 月",
    "school_name": "测试大学",
}


def tiny_png(path: Path) -> None:
    Image.new("RGB", (120, 60), (238, 242, 248)).save(path)


@contextmanager
def temp_workspace():
    """A small self-contained temp dir.

    ``tempfile.mkdtemp`` is avoided because some sandboxed Windows environments
    deny writes inside directories created that way. Plain ``mkdir`` + a UUID
    works everywhere and keeps the repository's tests dependency-free.
    """
    path = Path.cwd() / f".labreport-test-{uuid.uuid4().hex}"
    path.mkdir()
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)


def all_text(doc) -> list[str]:
    texts = [p.text for p in doc.paragraphs]
    for table in doc.tables:
        for row in table.rows:
            texts.extend(cell.text for cell in row.cells)
    return texts


class ReportTests(unittest.TestCase):
    def test_build_report_with_generated_cover(self) -> None:
        with temp_workspace() as tmp:
            tmp_path = Path(tmp)
            image = tmp_path / "demo.png"
            tiny_png(image)

            report = Report(meta=META)
            self.assertEqual(report.missing_placeholders, set())
            report.h1("1  概述")
            report.p("这是 **粗体** 与 `inline_code` 测试。")
            report.h2("1.1  表格")
            report.table(
                "表 1-1  测试表",
                ["A", "B"],
                [["1", "2"], ["3", "4"]],
                [5.0, 9.0],
            )
            report.figure(image, "图 1-1  测试图", width=8.0)
            report.code("int main(void)\n{\n    return 0;\n}")
            report.bullets(["第一点", "第二点"])
            report.ref("[1] 测试参考文献")
            report.h1("参考文献")
            report.p("[2] 另一条参考文献")

            out = tmp_path / "report.docx"
            report.save(out)
            self.assertTrue(out.is_file())

            doc = Document(out)
            # one cover-fields table + one content table
            self.assertEqual(len(doc.tables), 2)
            self.assertEqual(len(doc.inline_shapes), 1)
            texts = all_text(doc)
            self.assertFalse(any("{{" in text for text in texts))
            self.assertFalse(any("**" in text for text in texts))
            self.assertIn("这是 粗体 与 inline_code 测试。", texts)
            self.assertEqual(doc.sections[0].first_page_footer.paragraphs[0].text, "测试大学")
            # The generated cover must not add header references. This is a
            # LibreOffice compatibility constraint (see fill_placeholders).
            self.assertFalse(doc.sections[0]._sectPr.findall(qn("w:headerReference")))

    def test_missing_placeholders_are_reported(self) -> None:
        report = Report()
        self.assertIn("school_name", report.missing_placeholders)
        self.assertIn("student_name", report.missing_placeholders)

    def test_trim_cover_paragraphs(self) -> None:
        with temp_workspace() as tmp:
            tmp_path = Path(tmp)
            cover = tmp_path / "cover.docx"
            doc = Document()
            doc.add_paragraph("COVER-1")
            doc.add_paragraph("COVER-2")
            doc.add_paragraph("REMOVE-ME")
            doc.save(cover)

            report = Report(cover=cover, keep_cover_paragraphs=2)
            report.h1("正文")
            out = tmp_path / "report.docx"
            report.save(out)

            doc = Document(out)
            texts = [p.text for p in doc.paragraphs]
            self.assertIn("COVER-1", texts)
            self.assertIn("COVER-2", texts)
            self.assertNotIn("REMOVE-ME", texts)

    def test_spec_default_build_has_no_cover_and_explicit_cover_still_works(self) -> None:
        from docx import Document
        from labreport.cover import create_cover_docx

        with temp_workspace() as tmp:
            tmp_path = Path(tmp)
            spec_file = tmp_path / "report.json"
            spec_file.write_text(
                json.dumps(
                    {
                        "meta": {"report_title": "无封面测试", "student_name": "本地姓名"},
                        "sections": [{"type": "h1", "text": "1 正文标题"}, {"type": "p", "text": "第一段正文。"}],
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            result = build_from_spec(spec_file)
            doc = Document(result.docx)
            nonempty = [p for p in doc.paragraphs if p.text.strip()]
            self.assertTrue(nonempty)
            self.assertEqual(nonempty[0].text, "1 正文标题")
            self.assertFalse(nonempty[0].paragraph_format.page_break_before)
            self.assertNotIn("本地姓名", "\n".join(p.text for p in doc.paragraphs))

            cover_path = create_cover_docx(tmp_path / "cover.docx")
            out2 = tmp_path / "with_cover.docx"
            build_from_spec(spec_file, output=out2, cover=cover_path)
            doc2 = Document(out2)
            texts2 = [p.text for p in doc2.paragraphs] + [c.text for t in doc2.tables for r in t.rows for c in r.cells]
            self.assertTrue(any("本地姓名" in t for t in texts2))

    def test_build_from_toml(self) -> None:
        with temp_workspace() as tmp:
            tmp_path = Path(tmp)
            tiny_png(tmp_path / "fig.png")
            spec = tmp_path / "report.toml"
            spec.write_text(
                """\
[meta]
report_title = "TOML 测试"
course_name = "测试课程"
course_code = "TEST-002"
student_name = "张三"
student_id = "2026000001"
class_name = "1 班"
teacher_name = "李老师"
submit_date = "2026 年 12 月"
school_name = "测试大学"

[[sections]]
type = "h1"
text = "1  概述"

[[sections]]
type = "p"
text = "正文 **加粗** 与 `code`。"

[[sections]]
type = "table"
caption = "表 1-1  测试"
headers = ["A", "B"]
rows = [["x", "y"]]

[[sections]]
type = "figure"
path = "fig.png"
caption = "图 1-1  测试图"
width = 8.0

[[sections]]
type = "code"
text = "int main(void) { return 0; }"
""",
                encoding="utf-8",
            )
            result = build_from_spec(spec)
            self.assertTrue(result.docx.is_file())
            self.assertEqual(result.missing_placeholders, set())
            doc = Document(result.docx)
            self.assertGreaterEqual(len(doc.tables), 1)
            self.assertEqual(len(doc.inline_shapes), 1)


class CliTests(unittest.TestCase):
    def test_init_then_build(self) -> None:
        with temp_workspace() as tmp:
            project = Path(tmp) / "myreport"
            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                self.assertEqual(main(["init", str(project)]), 0)
                self.assertTrue((project / "cover.docx").is_file())
                self.assertTrue((project / "report.toml").is_file())
                self.assertEqual(main(["build", str(project / "report.toml")]), 0)
                self.assertTrue((project / "report.docx").is_file())

    def test_schema_and_validate_commands(self) -> None:
        import json
        from labreport import report_json_schema

        with temp_workspace() as tmp:
            root = Path(tmp)
            schema_file = root / "schema.json"
            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                self.assertEqual(main(["schema", "-o", str(schema_file)]), 0)
            self.assertEqual(json.loads(schema_file.read_text(encoding="utf-8")), report_json_schema())

            project = root / "checked"
            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                self.assertEqual(main(["init", str(project)]), 0)
            check_out = io.StringIO()
            with redirect_stdout(check_out), redirect_stderr(io.StringIO()):
                self.assertEqual(main(["validate", str(project / "report.toml")]), 0)
            self.assertIn("未写出报告文件", check_out.getvalue())
            self.assertFalse((project / "report.docx").exists())

            bad_spec = root / "bad.json"
            bad_spec.write_text(
                json.dumps({"sections": [{"type": "p", "text": "x", "typo": 1}]}),
                encoding="utf-8",
            )
            err = io.StringIO()
            with redirect_stdout(io.StringIO()), redirect_stderr(err):
                self.assertEqual(main(["validate", str(bad_spec)]), 1)
            self.assertIn("$.sections[0].typo", err.getvalue())
            self.assertNotIn("Traceback", err.getvalue())

    def test_style_schema_matches_profile_and_null_width_builds(self) -> None:
        import json
        from dataclasses import fields
        from typing import get_type_hints
        from labreport import StyleProfile, report_json_schema

        style_props = report_json_schema()["properties"]["style"]["properties"]
        self.assertEqual(set(style_props), {f.name for f in fields(StyleProfile)})
        hints = get_type_hints(StyleProfile)
        self.assertEqual(
            {name for name, kind in hints.items() if kind is bool},
            {"body_justify", "left_align_long_code"},
        )

        with temp_workspace() as tmp:
            tmp_path = Path(tmp)
            image = tmp_path / "fig.png"
            tiny_png(image)
            spec_file = tmp_path / "spec.json"
            spec_file.write_text(
                json.dumps(
                    {
                        "style": {"body_justify": False},
                        "sections": [
                            {"type": "figure", "path": "fig.png", "width": None, "caption": None}
                        ],
                    }
                ),
                encoding="utf-8",
            )
            result = build_from_spec(spec_file)
            self.assertTrue(result.docx.is_file())
            self.assertEqual(len(Document(result.docx).inline_shapes), 1)


if __name__ == "__main__":
    unittest.main()
