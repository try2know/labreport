"""End-to-end local tests of the shared draft kernel (no real LLM or DOCX needed)."""
from __future__ import annotations

import argparse
import copy
import io
import json
import shutil
import unittest
import uuid
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from pathlib import Path

from labreport.draft import (
    check_sections,
    compose_workspace,
    make_local_outline,
    plan_workspace,
    prepare_contexts,
    validate_outline,
    validate_section_for_unit,
    write_workspace,
)
from labreport.draft_cli import handle_draft_command, register_draft_commands
from labreport.ingest import ingest_workspace
from labreport.json_io import read_json
from labreport.json_schema import validate_spec_data
from labreport.llm import LLMResult
from labreport.retrieval import redact_private_text


@contextmanager
def temp_workspace():
    path = Path.cwd() / f".labreport-test-{uuid.uuid4().hex}"
    path.mkdir()
    try:
        yield path
    finally:
        shutil.rmtree(path)


def tiny_png_bytes() -> bytes:
    import base64

    # Valid 1x1 RGB PNG (Pillow opens and re-saves it cleanly).
    return base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
    )


def _plan_payload() -> dict:
    return {
        "meta": {"report_title": "温度控制实验报告", "course_name": "嵌入式系统设计"},
        "style": {},
        "output": "report.docx",
        "requirements": [
            {"id": "r1", "text": "必须实现温度超过 25 摄氏度时报警", "source_ids": []},
        ],
        "sections": [
            {"id": "s001", "headings": [{"level": 1, "text": "1 实验概述"}, {"level": 2, "text": "1.1 实验目的"}], "goal": "说明温度采集与报警目标", "context_queries": ["实验目的", "25"], "requirement_ids": ["r1"]},
            {"id": "s002", "headings": [{"level": 1, "text": "1 实验概述"}, {"level": 2, "text": "1.2 实验环境"}], "goal": "说明开发板和软件环境", "context_queries": ["环境", "工具"], "requirement_ids": []},
            {"id": "s003", "headings": [{"level": 1, "text": "2 实验结果"}, {"level": 2, "text": "2.1 测试记录"}], "goal": "整理测试记录并分析缺失数据", "context_queries": ["测试结果", "数据"], "requirement_ids": ["r1"]},
        ],
    }


class _FakeLLM:
    def __init__(self):
        self.calls: list[list[dict]] = []
        self.section_calls: dict[str, int] = {}
        self.invalid_first_for: dict[str, bool] = {}
        self.asset_path: str | None = None

    def complete(self, messages, schema=None, purpose="test"):
        self.calls.append(copy.deepcopy(messages))
        if purpose == "outline_plan":
            return LLMResult(json.dumps(_plan_payload(), ensure_ascii=False), 100, 80, 180)
        section_id = purpose.split(":", 1)[1]
        self.section_calls[section_id] = self.section_calls.get(section_id, 0) + 1
        if section_id in self.invalid_first_for:
            if self.section_calls[section_id] == 1:
                return LLMResult(
                    json.dumps({"blocks": [{"type": "h1", "text": "SHOULD_NOT_BE_RESENT 假标题"}], "provenance": {}, "unresolved_questions": []}, ensure_ascii=False)
                )
        blocks = [{"type": "p", "text": f"根据任务材料整理的第 {section_id} 节内容。"}]
        if section_id == "s003":
            if self.asset_path:
                blocks.append({"type": "figure", "path": self.asset_path, "caption": "图 2-1 示例运行记录", "width": 30.0})
            blocks.append({"type": "plain", "text": "按任务阈值判定时，温度达到 25 ℃ 应触发报警；参考正常传感器表现，连续三次测量应呈现稳定的阈值响应。"})
        return LLMResult(
            json.dumps(
                {
                    "blocks": blocks,
                    "provenance": {"mode": "local_material", "source_block_ids": ["blk_00001"], "notes": "测试桩"},
                    "unresolved_questions": ["需要填入真实三次测试数据"] if section_id == "s003" else [],
                },
                ensure_ascii=False,
            ),
            50,
            30,
            80,
        )


def _make_materials(root: Path) -> Path:
    mat = root / "materials"
    mat.mkdir()
    (mat / "实验任务书.md").write_text(
        "# 温度控制实验任务书\n\n"
        "## 实验目的\n掌握 SHT20 温度采集与阈值控制方法。\n\n"
        "## 实验要求\n必须实现温度超过 25 ℃ 时蜂鸣器报警。\n\n"
        "提交时正文应包含实验原理、步骤、结果表格与误差分析，并说明未测数据。\n",
        encoding="utf-8",
    )
    (mat / "评分标准.md").write_text("评分要求：结果分析 30 分，数据真实性占主要权重。\n", encoding="utf-8")
    (mat / "个人信息.md").write_text("姓名：不可外发同学甲\n学号：202699887766\n", encoding="utf-8")
    (mat / "示例范文.txt").write_text("范文全文：这是学长的参考报告独特句子，绝不应进入写作提示词。\n", encoding="utf-8")
    (mat / "node_modules" / "junk").mkdir(parents=True)
    (mat / "node_modules" / "junk" / "huge.js").write_text("SHOULD_PRUNE_NODE_MODULES", encoding="utf-8")
    (mat / "运行截图.png").write_bytes(tiny_png_bytes())
    return mat


class DraftKernelTests(unittest.TestCase):
    def test_ingest_privacy_pruning_and_brief(self) -> None:
        with temp_workspace() as tmp:
            root = Path(tmp)
            mat = _make_materials(root)
            work = mat / ".labreport-work"  # Deliberately inside source tree; must not ingest itself.
            s1 = ingest_workspace(mat, work, enable_ocr=False)
            s2 = ingest_workspace(mat, work, enable_ocr=False)
            self.assertEqual((s1["files"], s2["files"]), (5, 5))  # task, rubric, personal, sample, png
            manifest = read_json(work / "manifest.json")
            names = [f["file"] for f in manifest["files"]]
            self.assertFalse(any("node_modules" in n or ".labreport-work" in n for n in names))
            self.assertTrue(any("personal" in f["roles"] and f["local_only"] for f in manifest["files"]))
            self.assertEqual(len(read_json(work / "assets.json")), 1)  # 1x1 standalone image kept; embedded tiny icons filtered
            brief_text = (work / "brief.json").read_text(encoding="utf-8")
            self.assertNotIn("不可外发同学甲", brief_text)
            self.assertNotIn("202699887766", brief_text)
            self.assertNotIn("独特句子", brief_text)
            self.assertIn("25", brief_text)
            self.assertEqual(redact_private_text("姓名：张三 邮箱 a@b.com"), "姓名：[已隐藏] 邮箱 [邮箱已隐藏]")

    def test_extract_cache_key_respects_character_limit_parameter(self) -> None:
        with temp_workspace() as tmp:
            root = Path(tmp)
            mat = root / "materials"
            mat.mkdir()
            long_text = "这是一段用于测试抽取缓存参数隔离的任务要求。" * 30
            (mat / "任务书.txt").write_text(long_text, encoding="utf-8")
            work = root / "work"
            ingest_workspace(mat, work, enable_ocr=False, max_file_chars=100)
            first = read_json(work / "blocks.json")
            first_chars = sum(len(b["text"]) for b in first)
            self.assertLessEqual(first_chars, 120)
            ingest_workspace(mat, work, enable_ocr=False, max_file_chars=5000)
            second = read_json(work / "blocks.json")
            second_chars = sum(len(b["text"]) for b in second)
            self.assertGreater(second_chars, first_chars + 500)

    def test_outline_plan_protection_and_context_privacy(self) -> None:
        with temp_workspace() as tmp:
            root = Path(tmp)
            mat = _make_materials(root)
            work = root / "work"
            ingest_workspace(mat, work, enable_ocr=False)
            llm = _FakeLLM()
            plan = plan_workspace(work, llm)
            self.assertEqual(len(plan["sections"]), 3)
            # Human edit must be protected by default (no LLM call).
            plan["meta"]["report_title"] = "人工修改后的标题"
            (work / "outline.json").write_text(json.dumps(plan, ensure_ascii=False), encoding="utf-8")
            again = plan_workspace(work, llm, force=False)
            self.assertEqual(again["meta"]["report_title"], "人工修改后的标题")
            self.assertEqual(len(llm.calls), 1)

            contexts = prepare_contexts(work)
            self.assertEqual(len(contexts), 3)
            all_ctx_text = "".join(p.read_text(encoding="utf-8") for p in contexts)
            self.assertNotIn("不可外发同学甲", all_ctx_text)
            self.assertNotIn("独特句子", all_ctx_text)
            # Source filenames of image assets are also not leaked into prompts.
            self.assertNotIn("运行截图.png", all_ctx_text)

    def test_write_resume_bad_file_repair_bounded_retry_and_compose(self) -> None:
        with temp_workspace() as tmp:
            root = Path(tmp)
            mat = _make_materials(root)
            work = root / "work"
            ingest_workspace(mat, work, enable_ocr=False)
            llm = _FakeLLM()
            plan_workspace(work, llm)
            assets = read_json(work / "assets.json")
            llm.asset_path = assets[0]["path"]
            llm.invalid_first_for["s001"] = True

            # Pre-existing CORRUPT section file must be regenerated, not blindly skipped.
            (work / "sections").mkdir(exist_ok=True)
            (work / "sections" / "s001.json").write_text('{"blocks": [{"type": "p"}]}', encoding="utf-8")

            stats = write_workspace(work, llm, max_retries=1)
            # s001: 1 retry pair (2 calls); s002: 1; s003: 1 => 4 calls.
            self.assertEqual(stats["generated"], 3)
            self.assertEqual(llm.calls.__len__(), 5)  # 1 plan + 4 section calls
            # Retry feedback must contain concise validator error, never full invalid previous response.
            retry_user = llm.calls[2][-1]["content"]
            self.assertIn("上一次输出未通过本地校验", retry_user)
            self.assertNotIn("SHOULD_NOT_BE_RESENT", retry_user)

            # Second run skips all 3 valid sections with zero LLM calls.
            before = len(llm.calls)
            stats2 = write_workspace(work, llm, force=False, max_retries=1)
            self.assertEqual(stats2["skipped"], 3)
            self.assertEqual(stats2["llm_calls"], 0)
            self.assertEqual(len(llm.calls), before)

            section_check = check_sections(work)
            self.assertTrue(section_check["complete"])

            out_json = root / "out" / "report.json"
            compose_workspace(work, output_json=out_json, meta_overrides={"student_id": "00123"})
            spec = read_json(out_json)
            validate_spec_data(spec)  # real engine schema validation (pure)
            h1s = [b["text"] for b in spec["sections"] if b["type"] == "h1"]
            self.assertEqual(h1s, ["1 实验概述", "2 实验结果"])  # shared parent h1 emitted once
            h2s = [b["text"] for b in spec["sections"] if b["type"] == "h2"]
            self.assertEqual(h2s, ["1.1 实验目的", "1.2 实验环境", "2.1 测试记录"])
            self.assertEqual(spec["meta"]["student_id"], "00123")
            figs = [b for b in spec["sections"] if b["type"] == "figure"]
            self.assertEqual(len(figs), 1)
            self.assertLessEqual(figs[0]["width"], 14.6)  # 30cm normalized locally to cover width
            self.assertTrue((out_json.parent / figs[0]["path"]).is_file())  # asset copied next to report.json
            prov = read_json(out_json.parent / "report_provenance.json")
            self.assertEqual(prov["unresolved_total"], 1)
            # Missing data is described in prose; visible placeholders stay out of the report.
            self.assertFalse(any("【待补充" in b.get("text", "") for b in spec["sections"]))
            self.assertTrue(any("阈值判定" in b.get("text", "") for b in spec["sections"]))

    def test_zero_llm_cli_local_outline_and_skill_style_section_flow(self) -> None:
        parser = argparse.ArgumentParser()
        sub = parser.add_subparsers(dest="command", required=True)
        register_draft_commands(sub)
        with temp_workspace() as tmp:
            root = Path(tmp)
            mat = _make_materials(root)
            work = root / "skill_work"
            # Run real CLI handlers for the Skill path; none of these touch an LLM or DOCX writer.
            cmds = [
                ["ingest", str(mat), "--workdir", str(work), "--no-ocr"],
                ["draft", str(mat), "--workdir", str(work), "--local-outline", "--plan-only", "--no-ocr"],
            ]
            # First ingest; second draft reuses and produces local outline + contexts without model args.
            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                for argv in cmds:
                    args = parser.parse_args(argv)
                    self.assertEqual(handle_draft_command(args), 0)

            outline = read_json(work / "outline.json")
            self.assertGreaterEqual(len(outline["sections"]), 4)
            summary = check_sections(work)
            self.assertFalse(summary["complete"])
            self.assertEqual(len(summary["missing"]), len(outline["sections"]))

            # Host Agent writes each section JSON itself, using paths from its context packet.
            for unit in outline["sections"]:
                ctx = read_json(work / "contexts" / f"{unit['id']}.json")
                blocks = [{"type": "p", "text": f"{unit['headings'][-1]['text']} 的本地材料分析。"}]
                asset = ctx["allowed_assets"][0]["path"] if ctx["allowed_assets"] else None
                data = {"blocks": blocks, "provenance": {"mode": "local_material"}, "unresolved_questions": []}
                (work / "sections" / f"{unit['id']}.json").parent.mkdir(exist_ok=True)
                (work / "sections" / f"{unit['id']}.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

            check = check_sections(work)
            self.assertTrue(check["complete"])
            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                compose_args = parser.parse_args(["compose", "--workdir", str(work), "-o", str(root / "out.json")])
                self.assertEqual(handle_draft_command(compose_args), 0)
            validate_spec_data(read_json(root / "out.json"))

    def test_unresolved_task_scanned_pdf_blocks_blind_writing(self) -> None:
        with temp_workspace() as tmp:
            root = Path(tmp)
            mat = _make_materials(root)
            work = root / "work"
            ingest_workspace(mat, work, enable_ocr=False)
            make_local_outline(work)
            manifest = read_json(work / "manifest.json")
            manifest["unresolved_pages"].append({"file": "任务扫描.pdf", "page": 2, "roles": ["task"], "reason": "no text"})
            from labreport.json_io import atomic_write_json

            atomic_write_json(work / "manifest.json", manifest)
            llm = _FakeLLM()
            before = len(llm.calls)
            with self.assertRaises(ValueError) as ctx:
                write_workspace(work, llm)
            self.assertIn("--allow-incomplete-sources", str(ctx.exception))
            self.assertEqual(len(llm.calls), before)

    def test_compose_also_blocks_unresolved_sources_for_skill_bypass(self) -> None:
        from labreport.json_io import atomic_write_json

        with temp_workspace() as tmp:
            root = Path(tmp)
            mat = _make_materials(root)
            work = root / "work"
            ingest_workspace(mat, work, enable_ocr=False)
            outline = make_local_outline(work)
            for unit in outline["sections"]:
                data = {"blocks": [{"type": "p", "text": "本小节基于现有材料整理。"}], "provenance": {"mode": "local_material"}, "unresolved_questions": []}
                (work / "sections" / f"{unit['id']}.json").parent.mkdir(exist_ok=True)
                (work / "sections" / f"{unit['id']}.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

            manifest = read_json(work / "manifest.json")
            manifest["unresolved_pages"].append({"file": "任务扫描.pdf", "page": 3, "roles": ["task"], "reason": "OCR 未识别"})
            atomic_write_json(work / "manifest.json", manifest)
            with self.assertRaises(ValueError):
                compose_workspace(work)
            # Only explicit user-approved override permits composition.
            out = compose_workspace(work, allow_incomplete_sources=True)
            self.assertTrue(out.is_file())

    def test_brief_content_overview_and_ai_format_design_prompt(self) -> None:
        with temp_workspace() as tmp:
            root = Path(tmp)
            mat = root / "materials"
            mat.mkdir()
            (mat / "实验指导书.md").write_text(
                "# 实验指导书\n\n"
                "## 实验一：双绞线的制作与测试\n实验目的：掌握双绞线的制作与测试\n实验器材：压线钳、测线仪\n\n"
                "## 实验二：VLAN 设置\n【实验目的】：\n熟练交换机命令\n",
                encoding="utf-8",
            )
            work = root / "work"
            ingest_workspace(mat, work, enable_ocr=False)
            brief = read_json(work / "brief.json")
            self.assertIn("content_overview", brief)
            heading_texts = [h["text"] for item in brief["content_overview"] for h in item["headings"]]
            self.assertTrue(any("双绞线" in t for t in heading_texts))
            labels = [t for item in brief["content_overview"] for t in item["section_labels"]]
            self.assertTrue(any("实验目的" in t for t in labels))

            llm = _FakeLLM()
            plan_workspace(work, llm)
            system_prompt = llm.calls[0][0]["content"]
            user_payload = llm.calls[0][1]["content"]
            self.assertIn("自行设计", system_prompt)
            self.assertIn("has_report_template", user_payload)

    def test_default_outline_structure_when_task_only_lists_experiments(self) -> None:
        from labreport.draft import DEFAULT_OUTLINE_TITLES

        with temp_workspace() as tmp:
            root = Path(tmp)
            mat = root / "materials"
            mat.mkdir()
            (mat / "实验指导书.md").write_text(
                "# 计算机网络实验指导书\n\n"
                "## 实验一：双绞线的制作与测试\n内容一。\n\n"
                "## 实验二：局域网认识及VLAN的设置\n内容二。\n\n"
                "## 实验三：常见网络测试命令使用\n内容三。\n\n"
                "## 实验四：Cisco路由器的基本配置\n内容四。\n",
                encoding="utf-8",
            )
            work = root / "work"
            ingest_workspace(mat, work, enable_ocr=False)
            outline = make_local_outline(work)
            titles = [u["headings"][-1]["text"] for u in outline["sections"]]
            self.assertEqual(titles, list(DEFAULT_OUTLINE_TITLES))

    def test_docx_figures_get_caption_context_and_are_selected_for_sections(self) -> None:
        import importlib.util

        if importlib.util.find_spec("docx") is None:
            self.skipTest("需要 python-docx")
        from docx import Document
        from docx.shared import Inches
        from PIL import Image

        with temp_workspace() as tmp:
            root = Path(tmp)
            mat = root / "materials"
            mat.mkdir()
            img_buf = io.BytesIO()
            Image.new("RGB", (320, 200), (30, 120, 200)).save(img_buf, format="PNG")
            img_buf.seek(0)
            doc = Document()
            doc.add_heading("实验二：局域网认识及VLAN的设置", level=1)
            doc.add_paragraph("按照图2-5连接设备，PC1连接Fa0/3、PC3连接Fa0/13。")
            doc.add_picture(img_buf, width=Inches(2.0))
            doc.add_paragraph("图2-5 VLAN实验拓扑连接图")
            doc.add_paragraph("首先对VLAN 2进行配置，PC2连接Fa0/5、PC4连接Fa0/15。")
            doc.save(mat / "实验指导书.docx")
            # A personal screenshot must never enter public figure context.
            Image.new("RGB", (320, 200), (200, 30, 30)).save(mat / "个人信息截图.png")

            work = root / "work"
            ingest_workspace(mat, work, enable_ocr=False)
            assets = read_json(work / "assets.json")
            fig = next(a for a in assets if a.get("caption") == "图2-5 VLAN实验拓扑连接图")
            self.assertTrue(fig["public"])
            self.assertIn("按照图2-5连接设备", fig["context_before"])
            self.assertIn("首先对VLAN 2进行配置", fig["context_after"])
            self.assertIsNotNone(fig["block_anchor"])
            personal = next(a for a in assets if "个人信息截图" in a.get("source", ""))
            self.assertFalse(personal["public"])

            brief = read_json(work / "brief.json")
            self.assertTrue(any(f["caption"] == "图2-5 VLAN实验拓扑连接图" for f in brief["figure_overview"]))
            self.assertFalse(any(f["path"] == personal["path"] for f in brief["figure_overview"]))

            outline = {
                "meta": {"report_title": "VLAN 实验报告"},
                "style": {},
                "output": "report.docx",
                "requirements": [],
                "sections": [
                    {
                        "id": "s001",
                        "headings": [{"level": 1, "text": "3 实验拓扑与配置步骤"}],
                        "goal": "说明 VLAN 拓扑与端口配置步骤",
                        "context_queries": ["VLAN", "拓扑", "端口", "配置"],
                        "requirement_ids": [],
                    },
                    {
                        "id": "s002",
                        "headings": [{"level": 1, "text": "5 实验总结与心得"}],
                        "goal": "总结个人心得",
                        "context_queries": ["心得"],
                        "requirement_ids": [],
                    },
                ],
            }
            (work / "outline.json").write_text(json.dumps(outline, ensure_ascii=False), encoding="utf-8")
            prepare_contexts(work)
            ctx1 = read_json(work / "contexts" / "s001.json")
            self.assertTrue(any(f["path"] == fig["path"] for f in ctx1["figures"]))
            selected = next(f for f in ctx1["figures"] if f["path"] == fig["path"])
            self.assertEqual(selected["caption"], "图2-5 VLAN实验拓扑连接图")
            self.assertIn("按照图2-5连接设备", selected["context"])
            all_ctx = "".join(p.read_text(encoding="utf-8") for p in (work / "contexts").glob("*.json"))
            self.assertNotIn("个人信息截图.png", all_ctx)
            self.assertNotIn(personal["path"], all_ctx)

            # Default write: text-only content string. With vision=True, actual image bytes are attached.
            llm = _FakeLLM()
            write_workspace(work, llm, vision=False)
            first_user = llm.calls[0][1]["content"]
            self.assertIsInstance(first_user, str)
            llm2 = _FakeLLM()
            write_workspace(work, llm2, force=True, vision=True, vision_max_images=1)
            content = llm2.calls[0][1]["content"]
            self.assertIsInstance(content, list)
            image_parts = [p for p in content if isinstance(p, dict) and p.get("type") == "image_url"]
            self.assertEqual(len(image_parts), 1)
            self.assertTrue(image_parts[0]["image_url"]["url"].startswith("data:image/png;base64,"))

    def test_write_retries_when_model_outputs_missing_data_placeholder(self) -> None:
        with temp_workspace() as tmp:
            root = Path(tmp)
            mat = _make_materials(root)
            work = root / "work"
            ingest_workspace(mat, work, enable_ocr=False)
            plan_workspace(work, llm := _FakeLLM())
            original_complete = llm.complete
            attempts = {"n": 0}

            def flaky(messages, schema=None, purpose="test"):
                if purpose == "section:s002" and attempts["n"] == 0:
                    attempts["n"] += 1
                    llm.calls.append(copy.deepcopy(messages))
                    return LLMResult(
                        json.dumps(
                            {
                                "blocks": [{"type": "p", "text": "【待补充真实实验数据：环境参数】"}],
                                "provenance": {"mode": "needs_input"},
                                "unresolved_questions": ["缺环境参数"],
                            },
                            ensure_ascii=False,
                        )
                    )
                return original_complete(messages, schema=schema, purpose=purpose)

            llm.complete = flaky  # type: ignore[method-assign]
            stats = write_workspace(work, llm, section_ids=["s002"], max_retries=1)
            self.assertEqual(stats["generated"], 1)
            self.assertEqual(attempts["n"], 1)
            self.assertEqual(llm.section_calls.get("s002", 0) + attempts["n"], 2)
            saved = read_json(work / "sections" / "s002.json")
            self.assertFalse(any("待补充" in b.get("text", "") for b in saved["blocks"]))

    def test_section_schema_rejects_headings_and_unknown_images(self) -> None:
        unit = {"id": "u1", "headings": [{"level": 1, "text": "1 标题"}], "goal": "x", "context_queries": [], "requirement_ids": []}
        with self.assertRaises(ValueError):
            validate_section_for_unit(unit, {"blocks": [{"type": "h2", "text": "AI 私自加标题"}]})
        with self.assertRaises(ValueError):
            validate_section_for_unit(unit, {"blocks": [{"type": "figure", "path": "fake.png"}]}, allowed_assets={"assets/real.png"})


if __name__ == "__main__":
    unittest.main()
