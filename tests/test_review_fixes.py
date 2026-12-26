"""Regression tests for review fixes: privacy, metadata, stale sections, gitignore."""
from __future__ import annotations

import json
import unittest
from pathlib import Path

from labreport.builder import Report
from labreport.draft import (
    _figure_entries,
    _redact_messages,
    check_sections,
    compose_workspace,
    make_local_outline,
    plan_workspace,
    prepare_contexts,
    write_workspace,
)
from labreport.ingest import ingest_workspace
from labreport.json_io import read_json
from labreport.office_convert import _POWERPOINT_SCRIPT, _WORD_SCRIPT
from labreport.retrieval import format_block
from test_draft_pipeline import _FakeLLM, _make_materials, temp_workspace


class ReviewFixTests(unittest.TestCase):
    def test_gitignore_covers_recommended_local_dirs_and_secrets(self) -> None:
        gitignore = (Path(__file__).resolve().parents[1] / ".gitignore").read_text(encoding="utf-8")
        for entry in ("work_cache/", "out/", ".env", ".env.*", "student.json"):
            self.assertIn(entry, gitignore)

    def test_format_block_redacts_table_cell_data_and_source_label(self) -> None:
        block = {
            "id": "blk_00001",
            "kind": "table",
            "source": "张三_任务书.pdf",
            "text": "原始文字",
            "data": [
                ["姓名", "张三", "邮箱", "zhangsan@example.com"],
                ["学号", "202699887766", "手机", "13800138000"],
            ],
        }
        rendered = format_block(block)
        self.assertNotIn("张三_任务书", rendered)
        self.assertNotIn("zhangsan@example.com", rendered)
        self.assertNotIn("202699887766", rendered)
        self.assertNotIn("13800138000", rendered)
        self.assertIn("[已隐藏]", rendered)

    def test_figure_entries_and_final_messages_redact_text_but_keep_image_data(self) -> None:
        assets = [{
            "path": "assets/asset_001.png",
            "width": 100,
            "height": 100,
            "roles": ["task"],
            "public": True,
            "caption": "图1 姓名：李四 邮箱 li@example.com",
            "context_before": "手机号 13900139000；学号 202612345678",
            "context_after": "",
            "page": None,
            "block_anchor": 1,
        }]
        entries = _figure_entries(assets, {})
        self.assertEqual(len(entries), 1)
        self.assertNotIn("李四", entries[0]["caption"])
        self.assertNotIn("li@example.com", entries[0]["caption"])
        self.assertNotIn("13900139000", entries[0]["context"])
        self.assertNotIn("202612345678", entries[0]["context"])

        messages = [
            {"role": "system", "content": "系统提示"},
            {"role": "user", "content": [
                {"type": "text", "text": "姓名：王五，邮箱 wang@example.com"},
                {"type": "image_url", "image_url": {"url": "data:image/png;base64,QUJD12345678901234567890"}},
            ]},
        ]
        redacted = _redact_messages(messages)
        user_text = redacted[1]["content"][0]["text"]
        self.assertNotIn("王五", user_text)
        self.assertNotIn("wang@example.com", user_text)
        self.assertEqual(
            redacted[1]["content"][1]["image_url"]["url"],
            "data:image/png;base64,QUJD12345678901234567890",
        )

    def test_office_cleanup_only_targets_automation_processes(self) -> None:
        for script in (_WORD_SCRIPT, _POWERPOINT_SCRIPT):
            self.assertIn("/AUTOMATION", script)
            self.assertIn("Get-CimInstance Win32_Process", script)
            self.assertIn("if ($p -and $p.CommandLine -match '/AUTOMATION')", script)
            self.assertNotIn("foreach ($procId in $after)", script)

    def test_docx_metadata_cleared_and_title_author_preserved(self) -> None:
        report = Report(meta={"report_title": "元数据测试", "student_name": "测试学生"})
        props = report.doc.core_properties
        self.assertEqual(props.title, "元数据测试")
        self.assertEqual(props.author, "测试学生")
        self.assertEqual(props.comments, "")
        self.assertEqual(props.last_modified_by, "")
        self.assertNotEqual(props.created.year, 2013)

    def test_stale_section_rebuilt_and_manual_edit_protected(self) -> None:
        with temp_workspace() as tmp:
            root = Path(tmp)
            mat = _make_materials(root)
            work = root / "work"
            ingest_workspace(mat, work, enable_ocr=False)
            plan_workspace(work, llm := _FakeLLM())
            stats = write_workspace(work, llm)
            self.assertEqual(stats["generated"], 3)
            self.assertTrue((work / "section_hashes.json").is_file())
            ctx_before = read_json(work / "contexts" / "s001.json")["context_hash"]

            # Material changes -> context hash changes -> unmodified section auto-rebuilt.
            facts = work / "facts.md"
            facts.write_text(facts.read_text(encoding="utf-8") + "\n新增实测事实：报警阈值 25 ℃。\n", encoding="utf-8")
            prepare_contexts(work)
            self.assertNotEqual(ctx_before, read_json(work / "contexts" / "s001.json")["context_hash"])
            self.assertIn("s001", check_sections(work)["stale"])

            class CountingClient(_FakeLLM):
                def __init__(self):
                    super().__init__()
                    self.section_calls = {}

            client = CountingClient()
            stats2 = write_workspace(work, client)
            self.assertEqual(stats2["stale_rebuilt"], 3)
            self.assertEqual(stats2["generated"], 3)

            # Manual edit after generation -> stale_manual, and write preserves it.
            sec = work / "sections" / "s001.json"
            edited = read_json(sec)
            edited["blocks"] = [{"type": "p", "text": "人工修改过的正文，不能被自动覆盖。"}]
            sec.write_text(json.dumps(edited, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            facts.write_text(facts.read_text(encoding="utf-8") + "\n另一条新增事实。\n", encoding="utf-8")
            prepare_contexts(work)
            self.assertIn("s001", check_sections(work)["stale_manual"])
            client2 = CountingClient()
            stats3 = write_workspace(work, client2)
            self.assertEqual(stats3["stale_manual_kept"], 1)
            self.assertEqual(stats3["stale_rebuilt"], 2)
            self.assertEqual(read_json(sec)["blocks"][0]["text"], "人工修改过的正文，不能被自动覆盖。")

    def test_compose_prints_unresolved_checklist(self) -> None:
        import argparse
        import contextlib
        import io

        from labreport.draft_cli import handle_draft_command, register_draft_commands

        parser = argparse.ArgumentParser()
        sub = parser.add_subparsers(dest="command", required=True)
        register_draft_commands(sub)
        with temp_workspace() as tmp:
            root = Path(tmp)
            mat = _make_materials(root)
            work = root / "work"
            ingest_workspace(mat, work, enable_ocr=False)
            make_local_outline(work)
            for unit in read_json(work / "outline.json")["sections"]:
                data = {
                    "blocks": [{"type": "p", "text": "描述性正文。"}],
                    "provenance": {"mode": "analysis"},
                    "unresolved_questions": ["缺少本人实测的温度数据"],
                }
                (work / "sections" / f"{unit['id']}.json").parent.mkdir(exist_ok=True)
                (work / "sections" / f"{unit['id']}.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                args = parser.parse_args(["compose", "--workdir", str(work), "-o", str(root / "out.json")])
                self.assertEqual(handle_draft_command(args), 0)
            self.assertIn("待补充真实信息清单", err.getvalue())
            self.assertIn("缺少本人实测的温度数据", err.getvalue())


if __name__ == "__main__":
    unittest.main()
