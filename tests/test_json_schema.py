"""Pure-Python tests for JSON Schema export and spec validation.

These tests do not generate DOCX files and do not require an LLM.
"""
from __future__ import annotations

import json
import tomllib
import unittest
from pathlib import Path

from labreport.json_schema import (
    BLOCK_FIELDS,
    SpecValidationError,
    report_json_schema,
    validate_spec_data,
)

ROOT = Path(__file__).resolve().parents[1]


class JsonSchemaTests(unittest.TestCase):
    def test_demo_and_smartcar_examples_pass(self) -> None:
        for rel in ("examples/demo/report.toml", "examples/smartcar/report.toml"):
            data = tomllib.loads((ROOT / rel).read_text(encoding="utf-8"))
            validate_spec_data(data)
            # JSON round-trip proves compatibility with model-produced JSON.
            validate_spec_data(json.loads(json.dumps(data, ensure_ascii=False)))

    def test_all_eleven_block_types_and_no_extra_fields(self) -> None:
        valid_blocks = [
            {"type": "h1", "text": "1 标题", "page_break": False},
            {"type": "h2", "text": "1.1 标题"},
            {"type": "h3", "text": "1.1.1 标题"},
            {"type": "p", "text": "正文"},
            {"type": "plain", "text": "无缩进"},
            {"type": "ref", "text": "[1] 参考文献"},
            {"type": "bullets", "items": ["第一项", "第二项"]},
            {"type": "table", "headers": ["A", "B"], "rows": [[1, "文本"]]},
            {"type": "figure", "path": "fig.png"},
            {"type": "code", "text": "int main(void) { return 0; }"},
            {"type": "pagebreak"},
        ]
        self.assertEqual({b["type"] for b in valid_blocks}, set(BLOCK_FIELDS))
        validate_spec_data({"sections": valid_blocks})
        for block in valid_blocks:
            bad = {**block, "unexpected_field": True}
            with self.assertRaises(SpecValidationError) as ctx:
                validate_spec_data({"sections": [bad]})
            self.assertTrue(any("未知字段" in e for e in ctx.exception.errors))

    def test_schema_export_is_valid_json_and_stable(self) -> None:
        schema = report_json_schema()
        encoded = json.dumps(schema, ensure_ascii=False)
        self.assertTrue(encoded)
        self.assertEqual(schema["$schema"], "https://json-schema.org/draft/2020-12/schema")
        self.assertFalse(schema["additionalProperties"])
        self.assertEqual(schema["required"], ["sections"])
        refs = schema["properties"]["sections"]["items"]["oneOf"]
        targets = [schema["$defs"][r["$ref"].split("/")[-1]] for r in refs]
        self.assertEqual(
            {t["properties"]["type"]["const"] for t in targets},
            set(BLOCK_FIELDS),
        )
        # Caller mutation must not pollute later schema exports.
        schema["properties"]["sections"]["minItems"] = 999
        self.assertEqual(report_json_schema()["properties"]["sections"]["minItems"], 1)

    def test_committed_schema_file_is_in_sync(self) -> None:
        committed = json.loads((ROOT / "docs" / "report.schema.json").read_text(encoding="utf-8"))
        self.assertEqual(committed, report_json_schema())

    def test_package_version_matches_pyproject(self) -> None:
        import ast

        with (ROOT / "pyproject.toml").open("rb") as f:
            pyproject_version = tomllib.load(f)["project"]["version"]
        tree = ast.parse((ROOT / "labreport" / "__init__.py").read_text(encoding="utf-8"))
        init_version = None
        for node in tree.body:
            if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "__version__" for t in node.targets):
                init_version = ast.literal_eval(node.value)
        self.assertIsNotNone(init_version)
        self.assertEqual(init_version, pyproject_version)

    def test_error_paths_and_concise_exception_summary(self) -> None:
        data = {
            "sections": [
                {"type": "table", "capton": "拼写错误"}
                for _ in range(12)
            ]
        }
        with self.assertRaises(SpecValidationError) as ctx:
            validate_spec_data(data)
        err = ctx.exception
        self.assertTrue(any("$.sections[0].headers" in e for e in err.errors))
        self.assertTrue(any("$.sections[0].capton: 未知字段" in e for e in err.errors))
        # Exception string shows at most 8 issue lines plus one summary line,
        # while `.errors` preserves the complete list for programmatic callers.
        self.assertLessEqual(len(str(err).splitlines()), 10)
        self.assertIn("另有", str(err))
        self.assertGreater(len(err.errors), 20)

    def test_strict_boolean_numeric_and_nonfinite_types(self) -> None:
        invalid_cases = [
            {"style": {"body_justify": "false"}, "sections": [{"type": "p", "text": "x"}]},
            {"sections": [{"type": "h1", "text": "x", "page_break": "false"}]},
            {"cover_paragraphs": True, "sections": [{"type": "p", "text": "x"}]},
            {"sections": [{"type": "figure", "path": "x.png", "width": float("nan")}]},
            {"meta": {"nested": [1, 2]}, "sections": [{"type": "p", "text": "x"}]},
        ]
        for data in invalid_cases:
            with self.subTest(data=data):
                with self.assertRaises(SpecValidationError):
                    validate_spec_data(data)
        validate_spec_data(
            {"style": {"body_justify": False, "long_code_threshold": 20}, "sections": [{"type": "p", "text": "x"}]}
        )

    def test_numeric_ranges_colors_and_explicit_nulls(self) -> None:
        invalid_cases = [
            {"sections": [{"type": "figure", "path": "x.png", "width": 0}]},
            {"style": {"body_size": 0}, "sections": [{"type": "p", "text": "x"}]},
            {"style": {"h1_space_before": -1}, "sections": [{"type": "p", "text": "x"}]},
            {"style": {"table_header_fill": "#FFFFFF"}, "sections": [{"type": "p", "text": "x"}]},
            {"style": {"table_header_fill": "GGGGGG"}, "sections": [{"type": "p", "text": "x"}]},
        ]
        for data in invalid_cases:
            with self.assertRaises(SpecValidationError):
                validate_spec_data(data)
        validate_spec_data(
            {
                "cover": None,
                "meta": None,
                "style": None,
                "sections": [{"type": "figure", "path": "x.png", "width": None, "caption": None}],
            }
        )

    def test_cross_field_table_length_checks(self) -> None:
        data = {
            "sections": [
                {
                    "type": "table",
                    "headers": ["A", "B"],
                    "rows": [[1, 2], [3]],
                    "widths": [5.0, 5.0, 5.0],
                }
            ]
        }
        with self.assertRaises(SpecValidationError) as ctx:
            validate_spec_data(data)
        self.assertEqual(len(ctx.exception.errors), 2)
        self.assertTrue(any("$.sections[0].rows[1]" in e for e in ctx.exception.errors))
        self.assertTrue(any("$.sections[0].widths" in e for e in ctx.exception.errors))


if __name__ == "__main__":
    unittest.main()
