"""Tests for the section-workflow cost optimizations.

Covers: capabilities output, merged-chapter outline + subheading validation,
compact context packets, brief.material_facts, layout.h1_page_break and the
one-shot finalize command.
"""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from labreport.capabilities import build_capabilities
from labreport.draft import (
    compose_workspace,
    finalize_workspace,
    make_local_outline,
    prepare_contexts,
    validate_section_for_unit,
)
from labreport.ingest import ingest_workspace
from labreport.json_io import read_json


def _write_materials(root: Path) -> Path:
    mat = root / "materials"
    mat.mkdir()
    (mat / "实验指导书.md").write_text(
        "# 1 实验目的\n掌握排序算法的实现与性能比较方法。\n\n"
        "# 2 实验内容\n## 2.1 算法实现\n实现冒泡、插入、归并和快速排序。\n\n"
        "## 2.2 数据记录\n记录耗时、比较次数和交换次数。\n\n"
        "# 3 结果分析\n比较不同规模与输入模式下的耗时差异。\n",
        encoding="utf-8",
    )
    (mat / "实验数据.csv").write_text(
        "algorithm,n,time_ms\nbubble,1000,104.053\nquick,1000,2.367\n",
        encoding="utf-8",
    )
    (mat / "sort_demo.py").write_text(
        "import random\nSEED = 20261226\n\ndef bubble_sort(values):\n    return sorted(values)\n\n"
        "def quick_sort(values):\n    return sorted(values)\n",
        encoding="utf-8",
    )
    return mat


class WorkflowOptimizationTests(unittest.TestCase):
    def test_capabilities_lists_new_commands_and_style_preset(self) -> None:
        caps = build_capabilities()
        self.assertIn("capabilities", caps["commands"])
        self.assertIn("finalize", caps["commands"])
        self.assertIn("check-report", caps["commands"])
        self.assertEqual(caps["style_presets"]["cn_report_12pt"]["body_size"], 12.0)
        self.assertEqual(caps["style_presets"]["cn_report_12pt"]["body_first_line_indent"], 24.0)
        self.assertIn("check_report", caps)
        self.assertIn("page_count", caps)

    def test_merged_chapter_outline_and_subheading_validation(self) -> None:
        with tempfile.TemporaryDirectory(prefix="lr-opt-") as tmp:
            root = Path(tmp)
            mat = _write_materials(root)
            work = root / "work"
            ingest_workspace(mat, work, enable_ocr=False)
            outline = make_local_outline(work)
            self.assertEqual(outline["layout"], {"h1_page_break": False})
            units = outline["sections"]
            self.assertEqual(len(units), 3)
            merged = units[1]
            self.assertEqual([h["text"] for h in merged["headings"]], ["2 实验内容"])
            self.assertEqual(
                [h["text"] for h in merged["subheadings"]],
                ["2.1 算法实现", "2.2 数据记录"],
            )

            good = {
                "blocks": [
                    {"type": "h2", "text": "2.1 算法实现"},
                    {"type": "p", "text": "实现了四种排序算法。"},
                    {"type": "h2", "text": "2.2 数据记录"},
                    {"type": "p", "text": "记录了耗时与次数。"},
                ],
                "provenance": {"mode": "local_material"},
                "unresolved_questions": [],
            }
            normalized = validate_section_for_unit(merged, good)
            self.assertEqual(len(normalized["blocks"]), 4)

            missing = {
                "blocks": [
                    {"type": "h2", "text": "2.1 算法实现"},
                    {"type": "p", "text": "缺少 2.2 子标题。"},
                ],
                "provenance": {"mode": "local_material"},
                "unresolved_questions": [],
            }
            with self.assertRaises(ValueError):
                validate_section_for_unit(merged, missing)

            extra = {
                "blocks": [
                    {"type": "h2", "text": "2.1 算法实现"},
                    {"type": "h2", "text": "2.2 数据记录"},
                    {"type": "h2", "text": "2.3 私自增加"},
                ],
                "provenance": {"mode": "local_material"},
                "unresolved_questions": [],
            }
            with self.assertRaises(ValueError):
                validate_section_for_unit(merged, extra)

            plain_unit = units[0]
            with self.assertRaises(ValueError):
                validate_section_for_unit(
                    plain_unit,
                    {"blocks": [{"type": "h2", "text": "私自标题"}], "provenance": {"mode": "x"}},
                )

    def test_compact_context_and_material_facts(self) -> None:
        with tempfile.TemporaryDirectory(prefix="lr-opt-") as tmp:
            root = Path(tmp)
            mat = _write_materials(root)
            work = root / "work"
            ingest_workspace(mat, work, enable_ocr=False)
            brief = read_json(work / "brief.json")
            facts = brief["material_facts"]
            self.assertTrue(any(d["file"].endswith(".csv") for d in facts["data_previews"]))
            code = facts["code_outline"][0]
            self.assertIn("bubble_sort", code["functions"])
            self.assertTrue(any("SEED" in c for c in code["constants"]))
            make_local_outline(work)
            prepare_contexts(work)
            full = read_json(work / "contexts" / "s001.json")
            compact = read_json(work / "contexts" / "s001.compact.json")
            self.assertIn("outline_digest_headings", full)
            self.assertNotIn("outline_digest_headings", compact)
            self.assertIn("allowed_asset_paths", compact)
            self.assertLessEqual(len(compact["rules"]), 2)
            self.assertLess(
                len(json.dumps(compact, ensure_ascii=False)),
                len(json.dumps(full, ensure_ascii=False)),
            )
            # Merged unit's compact context declares subheadings.
            compact_merged = read_json(work / "contexts" / "s002.compact.json")
            self.assertEqual(len(compact_merged["subheadings"]), 2)

    def test_budget_hint_and_over_budget_report(self) -> None:
        with tempfile.TemporaryDirectory(prefix="lr-opt-") as tmp:
            root = Path(tmp)
            mat = _write_materials(root)
            work = root / "work"
            ingest_workspace(mat, work, enable_ocr=False)
            outline = make_local_outline(work)
            outline["layout"]["target_body_pages"] = 3
            outline["layout"]["max_body_pages"] = 4
            (work / "outline.json").write_text(json.dumps(outline, ensure_ascii=False), encoding="utf-8")
            prepare_contexts(work)
            compact = read_json(work / "contexts" / "s001.compact.json")
            self.assertIn("budget", compact)
            self.assertGreater(compact["budget"]["max_chars"], 0)

            (work / "sections").mkdir(exist_ok=True)
            long_text = "很长的正文内容。" * 400
            (work / "sections" / "s001.json").write_text(
                json.dumps(
                    {"blocks": [{"type": "p", "text": long_text}], "provenance": {"mode": "x"}, "unresolved_questions": []},
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            from labreport.draft import check_sections

            summary = check_sections(work)
            self.assertEqual(summary["valid"], 1)
            self.assertNotIn("s001", summary["missing"])
            self.assertEqual(summary["char_counts"]["s001"], len(long_text))
            self.assertEqual([x["section_id"] for x in summary["over_budget"]], ["s001"])

    def test_compose_h1_page_break_and_finalize_without_check(self) -> None:
        with tempfile.TemporaryDirectory(prefix="lr-opt-") as tmp:
            root = Path(tmp)
            mat = _write_materials(root)
            work = root / "work"
            ingest_workspace(mat, work, enable_ocr=False)
            outline = make_local_outline(work)
            (work / "sections").mkdir(exist_ok=True)
            for unit in outline["sections"]:
                blocks = [{"type": "p", "text": "本单元内容。"}]
                if unit.get("subheadings"):
                    blocks = []
                    for sub in unit["subheadings"]:
                        blocks.extend([
                            {"type": "h2", "text": sub["text"]},
                            {"type": "p", "text": f"{sub['text']} 的说明。"},
                        ])
                data = {"blocks": blocks, "provenance": {"mode": "local_material"}, "unresolved_questions": []}
                (work / "sections" / f"{unit['id']}.json").write_text(
                    json.dumps(data, ensure_ascii=False), encoding="utf-8"
                )
            out_json = compose_workspace(work)
            spec = read_json(out_json)
            h1_blocks = [b for b in spec["sections"] if b["type"] == "h1"]
            self.assertEqual(len(h1_blocks), 3)
            self.assertTrue(all(b.get("page_break") is False for b in h1_blocks))

            result = finalize_workspace(work, skip_check=True)
            self.assertTrue(result["ok"])
            self.assertTrue(Path(result["docx"]).is_file())
            self.assertIsNone(result["check_report"])


if __name__ == "__main__":
    unittest.main()
