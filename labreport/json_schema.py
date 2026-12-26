"""JSON Schema export and dependency-free validation for LabReport specs.

This module intentionally imports only the Python standard library so schema
validation can run quickly without touching DOCX files or an LLM. The exported
file uses standard JSON Schema Draft 2020-12. ``validate_spec_data`` evaluates
the exact keywords emitted by :func:`report_json_schema`, plus a small number of
cross-field checks that JSON Schema cannot express cleanly (for example, table
row length equaling header count).

Filesystem checks and page-content-width checks still belong to the builder and
to ``labreport validate``; a portable JSON Schema cannot know local margins.
"""
from __future__ import annotations

import math
import re
from typing import Any

TOP_LEVEL_KEYS = {"cover", "cover_paragraphs", "output", "meta", "style", "sections"}

BLOCK_FIELDS = {
    "h1": {"text", "page_break"},
    "h2": {"text"},
    "h3": {"text"},
    "p": {"text"},
    "plain": {"text"},
    "ref": {"text"},
    "bullets": {"items"},
    "table": {"caption", "headers", "rows", "widths"},
    "figure": {"path", "caption", "width"},
    "code": {"text"},
    "pagebreak": set(),
}

STYLE_FIELD_TYPES: dict[str, str] = {
    "body_font": "string",
    "latin_font": "string",
    "heading_font": "string",
    "code_font": "string",
    "body_size": "number",
    "body_line_spacing": "number",
    "body_first_line_indent": "number",
    "heading_line_spacing": "number",
    "h1_size": "number",
    "h2_size": "number",
    "h3_size": "number",
    "h1_space_before": "number",
    "h1_space_after": "number",
    "h2_space_before": "number",
    "h2_space_after": "number",
    "h3_space_before": "number",
    "h3_space_after": "number",
    "caption_size": "number",
    "caption_space_before": "number",
    "caption_space_after": "number",
    "table_size": "number",
    "code_size": "number",
    "inline_code_size": "number",
    "code_background": "string",
    "table_header_fill": "string",
    "table_border_color": "string",
    "body_justify": "boolean",
    "left_align_long_code": "boolean",
    "long_code_threshold": "integer",
}

_COLOR_FIELDS = {"code_background", "table_header_fill", "table_border_color"}
_META_SCALAR_TYPES = ("string", "number", "boolean")


class SpecValidationError(ValueError):
    """Raised when a spec violates schema or cross-field rules.

    ``errors`` keeps every concise path-prefixed issue for programmatic callers;
    the exception text shows the first eight to keep agent tool output short.
    """

    def __init__(self, errors: list[str]) -> None:
        self.errors = list(errors)
        shown = self.errors[:8]
        message = "内容规范校验失败：\n- " + "\n- ".join(shown)
        if len(self.errors) > len(shown):
            message += f"\n… 另有 {len(self.errors) - len(shown)} 个问题"
        super().__init__(message)


def _scalar_text_schema() -> dict[str, Any]:
    # Table cells and headers often contain numeric measurements.
    return {"type": ["string", "number"]}


def _style_property_schema(name: str, kind: str) -> dict[str, Any]:
    schema: dict[str, Any] = {"type": kind}
    if name in _COLOR_FIELDS:
        schema["pattern"] = "^[0-9A-Fa-f]{6}$"
    elif kind == "number" and (name.endswith("_size") or name.endswith("_line_spacing")):
        schema["exclusiveMinimum"] = 0
    elif kind == "number" and ("_space_before" in name or "_space_after" in name):
        schema["minimum"] = 0
    elif kind == "integer":
        schema["minimum"] = 0
    return schema


def _block_object(kind: str, properties: dict[str, Any], required: list[str]) -> dict[str, Any]:
    props: dict[str, Any] = {"type": {"type": "string", "const": kind}}
    props.update(properties)
    return {
        "type": "object",
        "properties": props,
        "required": ["type", *required],
        "additionalProperties": False,
    }


def _block_definitions() -> dict[str, dict[str, Any]]:
    text = {"type": "string"}
    return {
        "h1Block": _block_object(
            "h1",
            {"text": text, "page_break": {"type": "boolean"}},
            ["text"],
        ),
        "h2Block": _block_object("h2", {"text": text}, ["text"]),
        "h3Block": _block_object("h3", {"text": text}, ["text"]),
        "pBlock": _block_object("p", {"text": text}, ["text"]),
        "plainBlock": _block_object("plain", {"text": text}, ["text"]),
        "refBlock": _block_object("ref", {"text": text}, ["text"]),
        "bulletsBlock": _block_object(
            "bullets",
            {"items": {"type": "array", "items": {"type": "string"}}},
            ["items"],
        ),
        "tableBlock": _block_object(
            "table",
            {
                "caption": {"type": ["string", "null"]},
                "headers": {
                    "type": "array",
                    "minItems": 1,
                    "items": _scalar_text_schema(),
                },
                "rows": {
                    "type": "array",
                    "items": {"type": "array", "items": _scalar_text_schema()},
                },
                "widths": {
                    "type": ["array", "null"],
                    "minItems": 1,
                    "items": {"type": "number", "exclusiveMinimum": 0},
                },
            },
            ["headers", "rows"],
        ),
        "figureBlock": _block_object(
            "figure",
            {
                "path": {"type": "string", "minLength": 1},
                "caption": {"type": ["string", "null"]},
                "width": {"type": ["number", "null"], "exclusiveMinimum": 0},
            },
            ["path"],
        ),
        "codeBlock": _block_object("code", {"text": text}, ["text"]),
        "pagebreakBlock": _block_object("pagebreak", {}, []),
    }


def report_json_schema() -> dict[str, Any]:
    """Return a fresh standard JSON Schema (Draft 2020-12) for a report spec.

    ``sections`` is the only top-level required key. Optional block fields may be
    omitted or explicitly set to JSON ``null`` for ``caption`` / ``width``.
    """
    block_defs = _block_definitions()
    refs = [{"$ref": f"#/$defs/{name}"} for name in block_defs]
    meta_value = {"type": list(_META_SCALAR_TYPES)}
    style_properties = {
        name: _style_property_schema(name, kind)
        for name, kind in STYLE_FIELD_TYPES.items()
    }
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "LabReport 内容规范",
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "cover": {"type": ["string", "null"], "minLength": 1},
            "cover_paragraphs": {"type": "integer", "minimum": 0},
            "output": {"type": "string", "minLength": 1},
            "meta": {
                "type": ["object", "null"],
                "properties": {
                    key: meta_value
                    for key in (
                        "report_title",
                        "course_name",
                        "course_code",
                        "student_name",
                        "student_id",
                        "class_name",
                        "teacher_name",
                        "submit_date",
                        "school_name",
                    )
                },
                "additionalProperties": meta_value,
            },
            "style": {
                "type": ["object", "null"],
                "properties": style_properties,
                "additionalProperties": False,
            },
            "sections": {
                "type": "array",
                "minItems": 1,
                "items": {"oneOf": refs},
            },
        },
        "required": ["sections"],
        "$defs": block_defs,
    }


def _is_type(value: Any, kind: str) -> bool:
    if kind == "object":
        return isinstance(value, dict)
    if kind == "array":
        return isinstance(value, list)
    if kind == "string":
        return isinstance(value, str)
    if kind == "boolean":
        return isinstance(value, bool)
    if kind == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if kind == "number":
        return (
            isinstance(value, (int, float))
            and not isinstance(value, bool)
            and math.isfinite(value)
        )
    if kind == "null":
        return value is None
    raise ValueError(f"unsupported schema type {kind!r}")


def _type_label(value: Any) -> str:
    for kind in ("null", "boolean", "integer", "number", "string", "array", "object"):
        if _is_type(value, kind):
            return kind
    return type(value).__name__


def _walk_schema(
    schema: dict[str, Any],
    value: Any,
    path: str,
    root: dict[str, Any],
    errors: list[str],
) -> None:
    if "$ref" in schema:
        ref = schema["$ref"]
        if not ref.startswith("#/$defs/"):
            raise ValueError(f"unsupported external $ref: {ref}")
        target = root["$defs"][ref.split("/")[-1]]
        _walk_schema(target, value, path, root, errors)
        return

    if "oneOf" in schema:
        # Tagged block union: select by `type` so field-level errors stay specific.
        if not isinstance(value, dict) or "type" not in value:
            errors.append(f"{path}: 内容块必须是包含 type 的对象")
            return
        kind = value["type"]
        matches = [
            branch
            for branch in (root["$defs"][item["$ref"].split("/")[-1]] for item in schema["oneOf"])
            if branch["properties"]["type"]["const"] == kind
        ]
        if len(matches) != 1:
            allowed = "、".join(BLOCK_FIELDS)
            errors.append(f"{path}.type: 未知或不支持的块类型 {kind!r}（可用：{allowed}）")
            return
        _walk_schema(matches[0], value, path, root, errors)
        return

    expected = schema.get("type")
    if expected is not None:
        kinds = [expected] if isinstance(expected, str) else expected
        if not any(_is_type(value, kind) for kind in kinds):
            errors.append(f"{path}: 类型应为 {' 或 '.join(kinds)}，实际为 {_type_label(value)}")
            return

    if "const" in schema and value != schema["const"]:
        errors.append(f"{path}: 值必须为 {schema['const']!r}")

    if isinstance(value, str):
        if "minLength" in schema and len(value) < schema["minLength"]:
            errors.append(f"{path}: 字符串长度不能小于 {schema['minLength']}")
        if "pattern" in schema and re.search(schema["pattern"], value) is None:
            errors.append(f"{path}: 格式不符合 {schema['pattern']}（颜色应为 6 位十六进制，不带 #）")

    if _is_type(value, "number"):
        if "minimum" in schema and value < schema["minimum"]:
            errors.append(f"{path}: 数值不能小于 {schema['minimum']}")
        if "exclusiveMinimum" in schema and value <= schema["exclusiveMinimum"]:
            errors.append(f"{path}: 数值必须大于 {schema['exclusiveMinimum']}")

    if isinstance(value, list):
        if "minItems" in schema and len(value) < schema["minItems"]:
            errors.append(f"{path}: 数组至少需要 {schema['minItems']} 项")
        item_schema = schema.get("items")
        if isinstance(item_schema, dict):
            for index, item in enumerate(value):
                _walk_schema(item_schema, item, f"{path}[{index}]", root, errors)

    if isinstance(value, dict):
        properties = schema.get("properties", {})
        for key in schema.get("required", []):
            if key not in value:
                errors.append(f"{path}.{key}: 缺少必填字段")
        additional = schema.get("additionalProperties", True)
        for key, item in value.items():
            child_path = f"{path}.{key}"
            if key in properties:
                _walk_schema(properties[key], item, child_path, root, errors)
            elif additional is False:
                errors.append(f"{child_path}: 未知字段")
            elif isinstance(additional, dict):
                _walk_schema(additional, item, child_path, root, errors)


def validate_spec_data(data: Any) -> None:
    """Validate an already-parsed TOML/JSON/YAML dict; raise on failure.

    Pure structural checks follow the exported JSON Schema. Cross-field checks
    additionally require every table row and ``widths`` list to match the number
    of headers. This function does not read templates, images or write files.
    """
    root = report_json_schema()
    errors: list[str] = []
    _walk_schema(root, data, "$", root, errors)
    if errors:
        raise SpecValidationError(errors)

    for i, block in enumerate(data["sections"]):
        if block["type"] != "table":
            continue
        headers = block["headers"]
        base = f"$.sections[{i}]"
        for row_index, row in enumerate(block["rows"]):
            if len(row) != len(headers):
                errors.append(
                    f"{base}.rows[{row_index}]: 有 {len(row)} 列，与表头的 {len(headers)} 列不一致"
                )
        widths = block.get("widths")
        if widths is not None and len(widths) != len(headers):
            errors.append(
                f"{base}.widths: 有 {len(widths)} 项，与表头的 {len(headers)} 列不一致"
            )
    if errors:
        raise SpecValidationError(errors)
