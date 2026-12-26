"""Full-chain tests into real python-docx rendering (CI runs; local skips cleanly)."""
from __future__ import annotations

import importlib.util
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from labreport.llm import LLMResult

HAS_DOCX = importlib.util.find_spec("docx") is not None


class _FakePipelineClient:
    def complete(self, messages, schema=None, purpose="test"):
        if purpose == "outline_plan":
            payload = {
                "meta": {"report_title": "集成测试实验报告", "course_name": "嵌入式系统设计"},
                "style": {},
                "output": "report.docx",
                "requirements": [{"id": "r1", "text": "必须说明温度采集与阈值控制", "source_ids": []}],
                "sections": [
                    {
                        "id": "s001",
                        "headings": [{"level": 1, "text": "1 实验目的"}, {"level": 2, "text": "1.1 目标"}],
                        "goal": "说明实验目的",
                        "context_queries": ["目的", "温度"],
                        "requirement_ids": ["r1"],
                    },
                    {
                        "id": "s002",
                        "headings": [{"level": 1, "text": "1 实验目的"}, {"level": 2, "text": "1.2 指标"}],
                        "goal": "列出实验指标表",
                        "context_queries": ["指标", "阈值"],
                        "requirement_ids": ["r1"],
                    },
                ],
            }
            return LLMResult(json.dumps(payload, ensure_ascii=False), 100, 60, 160)
        blocks = [{"type": "p", "text": f"{purpose} 根据任务书生成的集成测试正文，说明温度采集与阈值控制原理。"}]
        if purpose.endswith("s002"):
            blocks.append({
                "type": "table",
                "caption": "表 1-1 阈值测试指标",
                "headers": ["项目", "设定值"],
                "widths": [8.0, 6.0],
                "rows": [["温度阈值", "25 ℃"]],
            })
        return LLMResult(
            json.dumps(
                {
                    "blocks": blocks,
                    "provenance": {"mode": "local_material", "source_block_ids": [], "notes": "integration fake"},
                    "unresolved_questions": [],
                },
                ensure_ascii=False,
            ),
            60,
            40,
            100,
        )


@unittest.skipUnless(HAS_DOCX, "需要 python-docx；CI 默认安装并执行")
class DraftToDocxIntegrationTests(unittest.TestCase):
    def test_one_command_draft_then_validate_then_build(self) -> None:
        from docx import Document
        from labreport.cli import main

        with tempfile.TemporaryDirectory(prefix="draft_full_") as td:
            root = Path(td)
            mat = root / "materials"
            mat.mkdir()
            (mat / "实验任务书.txt").write_text(
                "实验任务要求：掌握温度采集与阈值控制，设定报警温度为 25 ℃，分析测试结果。\n" * 3,
                encoding="utf-8",
            )
            work = root / "work"
            out_json = root / "out" / "report.json"
            fake = _FakePipelineClient()

            with patch("labreport.draft_cli._client_from_args", return_value=fake):
                self.assertEqual(main(["draft", str(mat), "--workdir", str(work), "--no-ocr", "-o", str(out_json)]), 0)
            self.assertTrue(out_json.is_file())
            docx_target = out_json.parent / "report.docx"
            self.assertFalse(docx_target.exists(), "draft 只合成 spec，不应偷偷生成 DOCX")

            # Full in-memory builder check (margins, table widths) writes no report file.
            self.assertEqual(main(["validate", str(out_json)]), 0)
            self.assertFalse(docx_target.exists())

            self.assertEqual(main(["build", str(out_json)]), 0)
            self.assertTrue(docx_target.is_file())
            doc = Document(docx_target)
            text = "\n".join(p.text for p in doc.paragraphs)
            self.assertIn("1 实验目的", text)
            self.assertIn("1.1 目标", text)
            self.assertIn("1.2 指标", text)
            self.assertEqual(text.count("1 实验目的"), 1)  # shared h1 emitted once
            self.assertTrue(any("温度阈值" in c.text for t in doc.tables for r in t.rows for c in r.cells))

    def test_staged_cli_and_local_student_identity_merge(self) -> None:
        from docx import Document
        from labreport.cli import main
        from labreport.json_io import read_json

        with tempfile.TemporaryDirectory(prefix="staged_full_") as td:
            root = Path(td)
            mat = root / "materials"
            mat.mkdir()
            (mat / "任务书.txt").write_text("任务要求：完成温度采集，必须说明阈值设置和实验分析。\n", encoding="utf-8")
            work = root / "work"
            fake = _FakePipelineClient()

            with patch("labreport.draft_cli._client_from_args", return_value=fake):
                self.assertEqual(main(["ingest", str(mat), "--workdir", str(work), "--no-ocr"]), 0)
                self.assertEqual(main(["plan", "--workdir", str(work)]), 0)
                self.assertTrue((work / "contexts" / "s001.json").is_file())

            # Student identity is edited locally and merged by compose, never needed by LLM prompts.
            student = read_json(work / "student.json")
            student.update({
                "student_name": "集成测试学生",
                "student_id": "001234",
                "class_name": "测试班",
                "teacher_name": "测试教师",
                "school_name": "示例大学",
                "course_code": "DEMO-1",
            })
            (work / "student.json").write_text(json.dumps(student, ensure_ascii=False), encoding="utf-8")

            # Capture prompt history during write to confirm personal identity is not sent to LLM.
            fake_capture = []

            class CapturingClient(_FakePipelineClient):
                def complete(self, messages, schema=None, purpose="test"):
                    fake_capture.append(json.dumps(messages, ensure_ascii=False))
                    return super().complete(messages, schema=schema, purpose=purpose)

            with patch("labreport.draft_cli._client_from_args", return_value=CapturingClient()):
                self.assertEqual(main(["write", "--workdir", str(work)]), 0)
            self.assertTrue(fake_capture)
            self.assertFalse(any("集成测试学生" in m or "001234" in m for m in fake_capture))

            out_json = root / "final.json"
            self.assertEqual(main(["compose", "--workdir", str(work), "-o", str(out_json)]), 0)
            meta = read_json(out_json)["meta"]
            self.assertEqual(meta["student_name"], "集成测试学生")
            self.assertEqual(meta["student_id"], "001234")

            # Default build: no cover, body starts on page 1.
            self.assertEqual(main(["build", str(out_json)]), 0)
            doc = Document(root / "report.docx")
            body_text = "\n".join(p.text for p in doc.paragraphs)
            self.assertNotIn("集成测试学生", body_text)
            first_nonempty = next(p for p in doc.paragraphs if p.text.strip())
            self.assertEqual(first_nonempty.text, "1 实验目的")

            # Explicit cover still fills local student identity.
            from labreport.cover import create_cover_docx

            cover_path = create_cover_docx(root / "cover.docx")
            with_cover = root / "with_cover.docx"
            self.assertEqual(main(["build", str(out_json), "--cover", str(cover_path), "-o", str(with_cover)]), 0)
            doc2 = Document(with_cover)
            all_text = "\n".join(p.text for p in doc2.paragraphs) + "\n" + "\n".join(
                c.text for t in doc2.tables for r in t.rows for c in r.cells
            )
            self.assertIn("集成测试学生", all_text)
            self.assertIn("001234", all_text)


if __name__ == "__main__":
    unittest.main()
