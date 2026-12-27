"""Shared local pipeline: materials -> contexts -> per-section JSON -> report.json.

Both the direct-API CLI (`draft`/`plan`/`write`) and the host-Agent Skill use this
exact contract. Local parsing, context building, validation, width normalization,
composition and existing report rendering consume zero LLM tokens.
"""
from __future__ import annotations

import base64
import copy
import hashlib
import json
import os
import re
import shutil
import sys
from pathlib import Path
from typing import Any

from .ingest import ingest_workspace
from .json_io import atomic_write_json, read_json
from .json_schema import SpecValidationError, report_json_schema, validate_spec_data
from .llm import extract_json
from .retrieval import BM25Index, redact_private_text, retrieve_excerpts, tokenize

SECTION_CONTENT_TYPES = ("p", "plain", "ref", "bullets", "table", "figure", "code")
SECTION_SUBHEADING_TYPES = ("h2", "h3")
_SECTION_DEF_NAMES = {
    "p": "pBlock",
    "plain": "plainBlock",
    "ref": "refBlock",
    "bullets": "bulletsBlock",
    "table": "tableBlock",
    "figure": "figureBlock",
    "code": "codeBlock",
    "h2": "h2Block",
    "h3": "h3Block",
}
_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")

# Built-in outline used when materials contain no usable report-section headings
# (no template, or the task document only lists experiment names). It lets the
# pipeline produce a structured report without any external template file.
DEFAULT_OUTLINE_TITLES = (
    "1 实验目的",
    "2 实验原理",
    "3 实验步骤",
    "4 结果分析",
    "5 总结心得",
)
_EXPERIMENT_TITLE_RE = re.compile(r"^\s*(实验|实训|项目|任务)\s*[一二三四五六七八九十百零〇0-9]+")


def _looks_like_experiment_title(text: str) -> bool:
    return bool(_EXPERIMENT_TITLE_RE.match(str(text or "")))


def section_output_schema() -> dict[str, Any]:
    full = report_json_schema()
    defs = {name: copy.deepcopy(full["$defs"][def_name]) for name, def_name in _SECTION_DEF_NAMES.items()}
    refs = [{"$ref": f"#/$defs/{name}"} for name in defs]
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "LabReport 单小节内容输出",
        "type": "object",
        "properties": {
            "blocks": {
                "type": "array",
                "minItems": 1,
                "items": {"oneOf": refs},
            },
            "provenance": {
                "type": "object",
                "properties": {
                    "mode": {"type": "string"},
                    "source_block_ids": {"type": "array", "items": {"type": "string"}},
                    "notes": {"type": "string"},
                },
                "additionalProperties": False,
            },
            "unresolved_questions": {"type": "array", "items": {"type": "string"}},
        },
        "required": ["blocks", "provenance", "unresolved_questions"],
        "additionalProperties": False,
        "$defs": defs,
    }


def plan_output_schema() -> dict[str, Any]:
    full = report_json_schema()
    heading = {
        "type": "object",
        "properties": {
            "level": {"type": "integer", "minimum": 1, "maximum": 3},
            "text": {"type": "string", "minLength": 1},
        },
        "required": ["level", "text"],
        "additionalProperties": False,
    }
    unit = {
        "type": "object",
        "properties": {
            "id": {"type": "string", "pattern": "^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$"},
            "headings": {"type": "array", "minItems": 1, "items": heading},
            "subheadings": {"type": "array", "items": heading},
            "goal": {"type": "string", "minLength": 1},
            "context_queries": {"type": "array", "items": {"type": "string"}},
            "requirement_ids": {"type": "array", "items": {"type": "string"}},
        },
        "required": ["id", "headings", "goal", "context_queries", "requirement_ids"],
        "additionalProperties": False,
    }
    req = {
        "type": "object",
        "properties": {
            "id": {"type": "string", "minLength": 1},
            "text": {"type": "string", "minLength": 1},
            "source_ids": {"type": "array", "items": {"type": "string"}},
        },
        "required": ["id", "text"],
        "additionalProperties": False,
    }
    layout = {
        "type": "object",
        "properties": {
            "min_body_pages": {"type": "integer", "minimum": 0},
            "max_body_pages": {"type": "integer", "minimum": 0},
            "target_body_pages": {"type": "integer", "minimum": 0},
            "cover_pages": {"type": "integer", "minimum": 0},
            "numbering": {"type": "string", "enum": ["global", "chapter"]},
            "h1_page_break": {"type": "boolean"},
        },
        "additionalProperties": False,
    }
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "LabReport 报告大纲规划",
        "type": "object",
        "properties": {
            "meta": copy.deepcopy(full["properties"]["meta"]),
            "style": copy.deepcopy(full["properties"]["style"]),
            "output": {"type": "string", "minLength": 1},
            "layout": layout,
            "requirements": {"type": "array", "items": req},
            "sections": {"type": "array", "minItems": 1, "items": unit},
        },
        "required": ["meta", "style", "requirements", "sections"],
        "additionalProperties": False,
    }


def validate_outline(data: Any) -> None:
    errors: list[str] = []
    if not isinstance(data, dict):
        raise SpecValidationError(["$: 大纲必须是 JSON 对象"])
    allowed_top = {"meta", "style", "cover", "cover_paragraphs", "output", "layout", "requirements", "sections"}
    for key in sorted(set(data) - allowed_top):
        errors.append(f"$.{key}: 未知大纲字段")

    layout = data.get("layout")
    if layout is not None:
        if not isinstance(layout, dict):
            errors.append("$.layout: 必须是对象")
        else:
            allowed_layout = {
                "min_body_pages", "max_body_pages", "target_body_pages",
                "cover_pages", "numbering", "h1_page_break",
            }
            for key in sorted(set(layout) - allowed_layout):
                errors.append(f"$.layout.{key}: 未知字段")
            for key in ("min_body_pages", "max_body_pages", "target_body_pages", "cover_pages"):
                if key in layout and (
                    isinstance(layout[key], bool) or not isinstance(layout[key], int) or layout[key] < 0
                ):
                    errors.append(f"$.layout.{key}: 必须是非负整数")
            if "numbering" in layout and layout["numbering"] not in ("global", "chapter"):
                errors.append("$.layout.numbering: 必须是 global 或 chapter")
            if "h1_page_break" in layout and not isinstance(layout["h1_page_break"], bool):
                errors.append("$.layout.h1_page_break: 必须是布尔值")
            if (
                isinstance(layout.get("min_body_pages"), int)
                and isinstance(layout.get("max_body_pages"), int)
                and layout["min_body_pages"] > layout["max_body_pages"]
            ):
                errors.append("$.layout: min_body_pages 不能大于 max_body_pages")

    # Reuse engine meta/style checks with a dummy paragraph.
    engine_probe: dict[str, Any] = {"sections": [{"type": "p", "text": "校验"}]}
    try:
        if "meta" in data:
            engine_probe["meta"] = data["meta"]
        if "style" in data:
            engine_probe["style"] = data["style"]
        if data.get("cover") is not None:
            engine_probe["cover"] = data["cover"]
        if data.get("cover_paragraphs") is not None:
            engine_probe["cover_paragraphs"] = data["cover_paragraphs"]
        if data.get("output") is not None:
            engine_probe["output"] = data["output"]
        validate_spec_data(engine_probe)
    except SpecValidationError as exc:
        errors.extend(e.errors)
    if not isinstance(data.get("meta"), dict) or not str(data.get("meta", {}).get("report_title") or "").strip():
        errors.append("$.meta.report_title: 必须提供非空报告题目")

    reqs = data.get("requirements", [])
    req_ids: set[str] = set()
    if not isinstance(reqs, list):
        errors.append("$.requirements: 必须是数组")
    else:
        for i, r in enumerate(reqs):
            if not isinstance(r, dict) or not isinstance(r.get("id"), str) or not str(r.get("text") or "").strip():
                errors.append(f"$.requirements[{i}]: 必须包含非空字符串 id 和 text")
                continue
            if r["id"] in req_ids:
                errors.append(f"$.requirements[{i}].id: 重复 ID {r['id']!r}")
            req_ids.add(r["id"])

    units = data.get("sections")
    if not isinstance(units, list) or not units:
        errors.append("$.sections: 必须是非空写作单元数组")
        raise SpecValidationError(errors)
    seen_ids: set[str] = set()
    for i, unit in enumerate(units):
        base = f"$.sections[{i}]"
        if not isinstance(unit, dict):
            errors.append(f"{base}: 必须是对象")
            continue
        for key in set(unit) - {"id", "headings", "subheadings", "goal", "context_queries", "requirement_ids"}:
            errors.append(f"{base}.{key}: 未知字段")
        uid = unit.get("id")
        if not isinstance(uid, str) or not _SAFE_ID_RE.match(uid):
            errors.append(f"{base}.id: 必须是 1~64 位字母数字开头，可含 _ 和 - 的安全 ID")
        elif uid in seen_ids:
            errors.append(f"{base}.id: 重复的单元 ID {uid!r}")
        else:
            seen_ids.add(uid)
        heads = unit.get("headings")
        if not isinstance(heads, list) or not heads:
            errors.append(f"{base}.headings: 必须是非空标题路径数组")
        else:
            prev_level = 0
            for j, h in enumerate(heads):
                hp = f"{base}.headings[{j}]"
                if not isinstance(h, dict) or not isinstance(h.get("text"), str) or not h["text"].strip():
                    errors.append(f"{hp}: 必须含非空 text 和整数 level")
                    continue
                level = h.get("level")
                if isinstance(level, bool) or not isinstance(level, int) or not (1 <= level <= 3):
                    errors.append(f"{hp}.level: 必须是 1、2 或 3")
                    continue
                if level < prev_level or level > prev_level + 1 and prev_level > 0:
                    errors.append(f"{hp}.level: 标题层级不能在路径中倒退或跨级跳跃")
                prev_level = level
        subs = unit.get("subheadings")
        if subs is not None:
            if not isinstance(subs, list):
                errors.append(f"{base}.subheadings: 必须是数组")
            else:
                seen_sub: set[tuple[int, str]] = set()
                for j, h in enumerate(subs):
                    hp = f"{base}.subheadings[{j}]"
                    if not isinstance(h, dict) or not isinstance(h.get("text"), str) or not h["text"].strip():
                        errors.append(f"{hp}: 必须含非空 text 和整数 level")
                        continue
                    level = h.get("level")
                    if isinstance(level, bool) or level not in (2, 3):
                        errors.append(f"{hp}.level: 必须是 2 或 3")
                        continue
                    key = (level, h["text"].strip())
                    if key in seen_sub:
                        errors.append(f"{hp}.text: 重复的子标题 {h['text'].strip()!r}")
                    seen_sub.add(key)
        if not isinstance(unit.get("goal"), str) or not unit["goal"].strip():
            errors.append(f"{base}.goal: 必须是非空写作目标字符串")
        if not isinstance(unit.get("context_queries"), list) or not all(isinstance(q, str) for q in unit.get("context_queries", [])):
            errors.append(f"{base}.context_queries: 必须是字符串数组")
        rids = unit.get("requirement_ids")
        if not isinstance(rids, list) or not all(isinstance(r, str) for r in rids):
            errors.append(f"{base}.requirement_ids: 必须是字符串数组")
        elif isinstance(reqs, list):
            for r in rids:
                if r not in req_ids:
                    errors.append(f"{base}.requirement_ids: 引用了不存在的 requirement id {r!r}")
    if errors:
        raise SpecValidationError(errors)


def _read_facts(workdir: Path, limit: int = 4000) -> str:
    path = workdir / "facts.md"
    if not path.is_file():
        return ""
    lines = [line for line in path.read_text(encoding="utf-8-sig").splitlines() if not line.lstrip().startswith("#")]
    return "\n".join(lines).strip()[:limit]


def _student_meta_all(workdir: Path) -> dict[str, Any]:
    path = workdir / "student.json"
    if not path.is_file():
        return {}
    data = read_json(path)
    if not isinstance(data, dict):
        raise ValueError("student.json 顶层必须是 JSON 对象")
    return {k: v for k, v in data.items() if k != "cover" and v is not None and v != ""}


def _cover_content_width(workdir: Path, cover_path: str | None = None) -> float:
    student_cover = ""
    sf = workdir / "student.json"
    if sf.is_file():
        student_cover = str(read_json(sf).get("cover") or "")
    chosen = cover_path or student_cover
    if not chosen:
        return 14.6
    try:
        from docx import Document  # type: ignore

        p = Path(chosen)
        cp = p if p.is_absolute() else (workdir / p)
        doc = Document(str(cp.resolve()))
        sec = doc.sections[0]
        return max(5.0, sec.page_width.cm - sec.left_margin.cm - sec.right_margin.cm)
    except Exception:
        return 14.6


def make_local_outline(workdir: str | Path, force: bool = False) -> dict[str, Any]:
    """Create a deterministic outline from template/task headings (0 LLM tokens)."""
    workdir = Path(workdir)
    out_file = workdir / "outline.json"
    if out_file.exists() and not force:
        data = read_json(out_file)
        validate_outline(data)
        return data
    manifest = read_json(workdir / "manifest.json")
    blocks = read_json(workdir / "blocks.json")
    brief = read_json(workdir / "brief.json")

    # Build local candidate requirements from explicit obligation sentences.
    reqs: list[dict[str, Any]] = []
    seen_req: set[str] = set()
    for b in blocks:
        if b.get("primary_role") not in ("task", "rubric", "template") and not ({"task", "rubric"} & set(b.get("roles", []))):
            continue
        for piece in re.split(r"[。；;\n]", str(b.get("text", ""))):
            text = piece.strip()
            if 8 <= len(text) <= 180 and re.search(r"(必须|要求|应当|应|提交|包含|需要完成|不少于|不得)", text):
                if text in seen_req:
                    continue
                seen_req.add(text)
                reqs.append({"id": f"r{len(reqs) + 1:03d}", "text": text, "source_ids": [b["id"]]})
                if len(reqs) >= 40:
                    break
        if len(reqs) >= 40:
            break

    tpl_heads = [b for b in blocks if b.get("kind") == "heading" and "template" in b.get("roles", []) and len(b["text"]) <= 60]
    task_heading_blocks = [
        b for b in blocks
        if b.get("kind") == "heading" and b.get("primary_role") == "task" and len(b["text"]) <= 60
    ]
    if task_heading_blocks:
        by_file: dict[str, list[dict[str, Any]]] = {}
        for b in task_heading_blocks:
            by_file.setdefault(str(b.get("source", "")), []).append(b)
        # Prefer headings from the main task/manual file; style/rubric/output files
        # often have their own H1 titles that are not report chapters.
        main_file = max(by_file, key=lambda f: len(by_file[f]))
        task_heads = [b for b in by_file[main_file] if not str(b.get("text", "")).strip().startswith("附录")]
        if len(task_heads) < 4:
            task_heads = [b for b in task_heading_blocks if not str(b.get("text", "")).strip().startswith("附录")]
    else:
        task_heads = [
            b for b in blocks
            if b.get("kind") == "heading" and b.get("primary_role") in ("task", "rubric", "unknown") and len(b["text"]) <= 60
        ]
    chosen_heads = tpl_heads if len(tpl_heads) >= 4 else []
    if not chosen_heads and len(task_heads) >= 4:
        # A lab manual's headings are usually experiment names ("实验一：…"),
        # not report sections. Only reuse them when they look like sections.
        title_like = sum(1 for b in task_heads if _looks_like_experiment_title(b["text"]))
        if title_like * 2 < len(task_heads):
            chosen_heads = task_heads

    paths: list[list[dict[str, Any]]] = []
    stack: dict[int, str] = {}
    for b in chosen_heads[:60]:
        level = min(3, max(1, int(b.get("heading_level", 1))))
        for k in list(stack):
            if k > level:
                stack.pop(k, None)
        stack[level] = b["text"].strip()
        paths.append([{"level": k, "text": stack[k]} for k in sorted(stack)])

    leaf_paths: list[list[dict[str, Any]]] = []
    for i, path in enumerate(paths):
        next_level = paths[i + 1][-1]["level"] if i + 1 < len(paths) else 0
        if i + 1 == len(paths) or next_level <= path[-1]["level"]:
            key = tuple((h["level"], h["text"]) for h in path)
            if not any(tuple((h["level"], h["text"]) for h in p) == key for p in leaf_paths):
                leaf_paths.append(path)
        if len(leaf_paths) >= 48:
            break

    if not leaf_paths:
        leaf_paths = [[{"level": 1, "text": title}] for title in DEFAULT_OUTLINE_TITLES]

    def heading_text(path: list[dict[str, Any]]) -> str:
        return " ".join(h["text"] for h in path)

    # Group sibling sub-sections under one H1 into a single writing unit when the
    # document has multiple top-level chapters. This cuts section files/contexts
    # (e.g. 5.1–5.4 become one chapter unit) while keeping the same headings; the
    # writer emits h2/h3 blocks for the declared subheadings.
    grouped: list[tuple[list[dict[str, Any]], list[list[dict[str, Any]]]]] = []
    for path in leaf_paths:
        head = path[:1] if path and path[0].get("level") == 1 else path
        if grouped and grouped[-1][0] == head:
            grouped[-1][1].append(path)
        else:
            grouped.append((head, [path]))
    can_merge = len(grouped) >= 2 and any(len(paths) >= 2 for _, paths in grouped)
    merged_units: list[tuple[list[dict[str, Any]], list[dict[str, Any]]]] = []
    if can_merge:
        for head, paths in grouped:
            if len(paths) >= 2:
                subs: list[dict[str, Any]] = []
                seen_sub: set[tuple[int, str]] = set()
                for p in paths:
                    for h in p[len(head):]:
                        if h.get("level") in (2, 3):
                            key = (int(h["level"]), str(h["text"]).strip())
                            if key not in seen_sub:
                                seen_sub.add(key)
                                subs.append({"level": key[0], "text": key[1]})
                merged_units.append((head, subs))
            else:
                merged_units.append((paths[0], []))
    else:
        merged_units = [(path, []) for path in leaf_paths]

    units = []
    for idx, (path, subheadings) in enumerate(merged_units, start=1):
        query_text = heading_text(path) + (
            " " + " ".join(h["text"] for h in subheadings) if subheadings else ""
        )
        words = {t for t in tokenize(query_text) if len(t) >= 2 and t.isalnum()}
        scored_reqs = []
        for r in reqs:
            rwords = {t for t in tokenize(r["text"]) if len(t) >= 2 and t.isalnum()}
            overlap = len(words & rwords)
            if overlap:
                scored_reqs.append((overlap, r["id"]))
        scored_reqs.sort(key=lambda item: (-item[0], item[1]))
        rids = [rid for _, rid in scored_reqs[:4]]
        if subheadings:
            goal = (
                f"围绕「{' / '.join(h['text'] for h in path)}」撰写本章报告内容，"
                f"必须覆盖子节：{'；'.join(h['text'] for h in subheadings)}。结合真实材料和实验数据，不编造测量结果。"
            )
        else:
            goal = f"围绕「{' / '.join(h['text'] for h in path)}」撰写本节报告内容，结合真实材料和实验数据，不编造测量结果。"
        unit: dict[str, Any] = {
            "id": f"s{idx:03d}",
            "headings": path,
            "goal": goal,
            "context_queries": [heading_text(path)] + [h["text"] for h in subheadings],
            "requirement_ids": rids,
        }
        if subheadings:
            unit["subheadings"] = subheadings
        units.append(unit)

    student_meta = _student_meta_all(workdir)
    title = str(student_meta.get("report_title") or "").strip()
    if not title:
        task_files = [f["file"] for f in manifest["files"] if f["primary_role"] == "task"]
        stem = Path(task_files[0]).stem if task_files else Path(manifest["source_root"]).name
        stem = re.sub(r"(实验|课程设计)?(任务书|任务要求|指导书|要求)$", "", stem).strip() or "实验"
        title = stem if "报告" in stem else f"{stem}实验报告"

    meta = {k: v for k, v in student_meta.items() if k in ("course_name", "course_code", "submit_date")}
    meta["report_title"] = title[:60]
    outline = {
        "meta": meta,
        "style": {},
        "output": "report.docx",
        "layout": {"h1_page_break": False},
        "requirements": reqs,
        "sections": units,
    }
    validate_outline(outline)
    atomic_write_json(out_file, outline)
    return outline


def _redact_message_text(value: str) -> str:
    """Final privacy guard for strings about to be sent to a model."""
    if value.startswith("data:") or len(value) > 200_000:
        return value  # base64 image data or oversized payload; never mangle image bytes
    return redact_private_text(value)


def _redact_messages(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Apply uniform redaction to every text part right before the LLM call."""
    out: list[dict[str, Any]] = []
    for message in messages:
        content = message.get("content")
        if isinstance(content, str):
            out.append({**message, "content": _redact_message_text(content)})
        elif isinstance(content, list):
            parts = []
            for item in content:
                if isinstance(item, dict) and item.get("type") == "image_url":
                    parts.append(item)
                elif isinstance(item, dict) and item.get("type") == "text":
                    parts.append({**item, "text": _redact_message_text(str(item.get("text", "")))})
                else:
                    parts.append(item)
            out.append({**message, "content": parts})
        else:
            out.append(message)
    return out


def plan_workspace(
    workdir: str | Path,
    llm_client: Any,
    *,
    force: bool = False,
    extra_instructions: str = "",
    max_retries: int = 1,
) -> dict[str, Any]:
    """Plan outline.json via LLM; reuse existing outline unless force=True."""
    workdir = Path(workdir)
    out_file = workdir / "outline.json"
    if out_file.exists() and not force:
        data = read_json(out_file)
        validate_outline(data)
        return data
    brief = read_json(workdir / "brief.json")
    schema = plan_output_schema()
    system = (
        "你是实验报告大纲规划器。只输出一个符合给定 JSON Schema 的 JSON 对象，不要 Markdown 代码围栏。"
        "规则：1) 结构来源：材料里有报告模板或明确章节要求时，遵循其章节顺序；"
        "没有模板时，请根据材料内容自行设计一份合适的实验报告格式——由内容决定是一份单次实验报告、多次实验合集还是课程设计报告，"
        "章节顺序、层级与粒度都按内容安排，标题要具体反映真实实验内容（例如把'实验一：双绞线的制作与测试'写成'1 双绞线的制作与测试'），不要机械套用固定模板；"
        "若材料包含多个实验且未要求分开成多份，可按每个实验一章组织，每章内再分目的、原理、步骤、结果等小节；"
        "2) meta 只放 report_title/course_name/course_code/submit_date 等公开字段，report_title 按材料内容起，不要编造学生个人信息；"
        "3) sections 是写作单元数组，id 用 s001、s002 这类 ASCII 安全 ID；headings 是从一级标题到本单元标题的完整路径（如 [{level:1,text:'1 概述'},{level:2,text:'1.1 背景'}]），层级不倒退；"
        "4) 每个单元的 goal 写清要写什么证据和分析；context_queries 提供 2~4 个用于本地检索原文的短查询；requirement_ids 必须来自 requirements 中的 id；"
        "5) 严禁编造实验数据、学校名称、学生信息或参考文献。篇幅适中，长报告拆成约 10~35 个可独立写作的单元。"
        + (("\n用户附加规划要求：" + extra_instructions[:2000]) if extra_instructions else "")
    )
    has_template = any("template" in (r.get("roles") or []) for r in brief.get("file_roles", []))
    base_user = json.dumps(
        {"brief": brief, "has_report_template": has_template, "local_facts": _read_facts(workdir)},
        ensure_ascii=False,
    )
    last_errors: list[str] = []
    for attempt in range(max_retries + 1):
        user = base_user
        if last_errors:
            user += "\n\n上一次大纲未通过本地校验。不要解释，重新输出完整 JSON。错误：\n- " + "\n- ".join(last_errors[:8])
        messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
        result = llm_client.complete(_redact_messages(messages), schema=schema, purpose="outline_plan")
        try:
            data = extract_json(result.text)
            validate_outline(data)
            # Ensure style and requirements arrays exist for downstream writers.
            data.setdefault("style", {})
            data.setdefault("requirements", [])
            data.setdefault("output", "report.docx")
            validate_outline(data)
            atomic_write_json(out_file, data)
            return data
        except ValueError as exc:
            last_errors = exc.errors if isinstance(exc, SpecValidationError) else [str(exc)[:500]]
    raise ValueError(f"大纲规划在 {max_retries + 1} 次生成后仍未通过校验：{'; '.join(last_errors[:3])}")


def _asset_notes(workdir: Path) -> dict[str, str]:
    path = workdir / "asset_notes.md"
    if not path.is_file():
        return {}
    notes: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key, val = key.strip(), val.strip()
        if key and val:
            notes[key] = val[:200]
    return notes


_FIGURE_STOP = set(
    "实验 目的 要求 内容 步骤 结果 分析 总结 心得 如下 所示 如图 可以 进行 使用 通过 以及 其中 "
    "分别 具体 主要 需要 注意 问题 方法 过程 相关 知识 基本 本次 报告 写出 画出 其他 相同 不同 "
    "说明 整理 结合 围绕 依据 证据 现象 设计 上机 任务 常见 操作 含义 理解 掌握 熟悉 学习 学会 "
    "能够 正确 知道 了解 个人 补充 留待 用户 收获".split()
)


def _figure_tokens(text: str) -> list[str]:
    return [t for t in tokenize(text) if len(t) > 1 and t not in _FIGURE_STOP]


def _figure_entries(assets: list[dict[str, Any]], notes: dict[str, str]) -> list[dict[str, Any]]:
    """Build public figure descriptions from captions, nearby text and optional notes."""
    entries: list[dict[str, Any]] = []
    for a in assets:
        if not a.get("public", True):
            continue
        if {"personal", "sample"} & set(a.get("roles") or []):
            continue
        path = str(a.get("path", ""))
        note = notes.get(path, "")
        caption = redact_private_text(str(a.get("caption") or "").strip())
        before = redact_private_text(str(a.get("context_before") or "").strip())
        after = redact_private_text(str(a.get("context_after") or "").strip())
        note = redact_private_text(notes.get(path, ""))
        if not (caption or note or before or after):
            continue
        context_parts = list(dict.fromkeys(p for p in (before, after) if p))
        entries.append({
            "path": path,
            "width": a.get("width"),
            "height": a.get("height"),
            "caption": (caption or note)[:120],
            "context": " … ".join(context_parts)[:360],
            "page": a.get("page"),
            "block_anchor": a.get("block_anchor"),
            "_text": " ".join([caption, note, before, after]),
        })
    return entries


def _select_figures(
    entries: list[dict[str, Any]],
    query: str,
    excerpts: str,
    *,
    max_figures: int = 6,
    char_budget: int = 2600,
) -> list[dict[str, Any]]:
    """Pick figures relevant to one section by lexical match + source-block adjacency."""
    if not entries:
        return []
    docs = [_figure_tokens(e["_text"]) for e in entries]
    df: dict[str, int] = {}
    for doc_tokens in docs:
        for token in set(doc_tokens):
            df[token] = df.get(token, 0) + 1
    n_docs = len(docs)
    query_tokens = [t for t in _figure_tokens(query) if 0 < df.get(t, 0) <= max(2, n_docs * 0.6)]
    if not query_tokens:
        return []
    index = BM25Index(docs)
    lexical = index.scores(" ".join(query_tokens))
    anchor_ids = {int(m) for m in re.findall(r"blk_(\d{5})", excerpts or "")}
    ranked: list[tuple[float, dict[str, Any]]] = []
    for entry, score in zip(entries, lexical):
        bonus = 0.0
        anchor = entry.get("block_anchor")
        if score > 0 and anchor is not None and any(abs(int(anchor) - i) <= 2 for i in anchor_ids):
            bonus = 2.0
        ranked.append((score + bonus, entry))
    ranked.sort(key=lambda item: -item[0])
    top_score = ranked[0][0] if ranked else 0.0
    cutoff = max(2.0, top_score * 0.35)
    selected: list[dict[str, Any]] = []
    used = 0
    for score, entry in ranked:
        if score < cutoff or len(selected) >= max_figures:
            break
        item = {k: v for k, v in entry.items() if not k.startswith("_")}
        item["caption"] = item["caption"][:80]
        item["context"] = item["context"][:300]
        if item.get("page") is None:
            item.pop("page", None)
        if item.get("block_anchor") is None:
            item.pop("block_anchor", None)
        size = len(json.dumps(item, ensure_ascii=False))
        if selected and used + size > char_budget:
            break
        selected.append(item)
        used += size
    return selected


def prepare_contexts(workdir: str | Path, char_budget: int = 9000) -> list[Path]:
    """Build deterministic per-section context packets for BOTH entry modes."""
    workdir = Path(workdir)
    outline = read_json(workdir / "outline.json")
    validate_outline(outline)
    blocks = read_json(workdir / "blocks.json")
    assets = read_json(workdir / "assets.json")
    student_all = _student_meta_all(workdir)
    public_meta = {k: v for k, v in student_all.items() if k in ("report_title", "course_name", "course_code", "submit_date")}
    req_map = {r["id"]: r["text"] for r in outline.get("requirements", [])}
    width = _cover_content_width(workdir)
    layout = dict(outline.get("layout") or {})
    target_pages = layout.get("target_body_pages") or layout.get("max_body_pages")
    total_chars = int(target_pages * 850) if isinstance(target_pages, int) and target_pages > 0 else None
    weights = [
        1.0 + 0.55 * len([h for h in (u.get("subheadings") or []) if isinstance(h, dict)])
        for u in outline["sections"]
    ]
    weight_sum = sum(weights) or 1.0
    digest_lines = []
    for u in outline["sections"][:80]:
        subs = "；".join(h["text"] for h in (u.get("subheadings") or []))
        digest_lines.append(
            f"{u['id']}: " + " / ".join(h["text"] for h in u["headings"]) + (f"（子节：{subs}）" if subs else "")
        )
    digest = "\n".join(digest_lines)[:6000]

    notes = _asset_notes(workdir)
    compact_assets = [
        {"path": a["path"], "width": a["width"], "height": a["height"]}
        for a in assets
        if a.get("public", True) and not ({"personal", "sample"} & set(a.get("roles") or []))
    ][:60]
    figure_entries = _figure_entries(assets, notes)
    facts = _read_facts(workdir)
    warn_messages = [w["message"] for w in source_warnings(workdir)]
    out_paths = []
    for unit_idx, unit in enumerate(outline["sections"]):
        subheadings = [h for h in (unit.get("subheadings") or []) if isinstance(h, dict)]
        req_texts = [req_map[r] for r in unit.get("requirement_ids", []) if r in req_map]
        budget = None
        if total_chars:
            share = total_chars * weights[unit_idx] / weight_sum
            budget = {
                "target_chars": int(round(share)),
                "max_chars": int(round(share * 1.15)),
                "total_target_chars": total_chars,
            }
        query = " ".join(
            [h["text"] for h in unit["headings"]]
            + [h["text"] for h in subheadings]
            + [unit["goal"]]
            + list(unit.get("context_queries", []))
            + req_texts
        )
        excerpts = retrieve_excerpts(
            blocks,
            query,
            char_budget=char_budget,
            top_k=14,
            exclude_sample=True,
        )
        figures = _select_figures(figure_entries, query, excerpts)
        context = {
            "section_id": unit["id"],
            "headings": unit["headings"],
            "goal": unit["goal"],
            "requirement_ids": unit.get("requirement_ids", []),
            "requirements_text": req_texts,
            "content_width_cm": round(width, 2),
            "outline_digest_headings": digest,
            "public_meta": public_meta,
            "user_facts": facts,
            "allowed_assets": compact_assets,
            "asset_notes": notes,
            "figures": figures,
            "material_excerpts": excerpts,
            "source_warnings": warn_messages,
            "rules": [
                "只输出本小节的 blocks、provenance、unresolved_questions JSON；不得放 h1 或 pagebreak（标题由本地大纲生成）。若本 context 提供 subheadings，则必须在 blocks 中用 h2/h3 块原样写出这些子标题，不得添加其他标题。",
                "只使用 material_excerpts、figures、user_facts 中的真实信息；严禁编造测量值并声称是本人实测。缺少本人实测数据、截图或参数时，正文不要写【待补充…】等占位字样，改用基于材料、指导书示例或一般原理的描述性表述（如预期现象、判定标准、操作要点、原因分析，或注明“按实验要求/参考示例/预期结果”的说明）把内容写完整；缺失的真实数据写入 unresolved_questions（不进正文，供 Agent 在对话中告知用户）。",
                "当本节是总结心得/实验体会类内容时，直接以学生第一人称视角写一份贴合本实验步骤与难点的自然心得（收获、关键细节、注意事项、改进方向），不写让用户填心得的占位，不编造过于具体的虚构事故或他人评价。",
                "figures 是材料中与本节相关的公开图片（含图注与上下文，如拓扑图、接线图、命令截图）。写实验步骤、拓扑、接线或配置时必须参考这些图的图注与上下文，不要忽略图片承载的信息而只写空泛步骤。",
                "figure.path 只能取自 allowed_assets 中的 path；优先使用 figures 中与本节直接对应的图，caption 用其图注或准确描述；asset_notes 明确说明的图片也可使用；不得插入无关图片。",
                "source_warnings 列出未能成功解析的材料（如旧版 Office 转换失败）；不得假装读过这些文件，相关部分只能用已知要求与通用知识描述，并在 unresolved_questions 中说明。",
            ],
        }
        if subheadings:
            context["subheadings"] = subheadings
        if budget:
            context["budget"] = budget
        context["context_hash"] = hashlib.sha256(
            json.dumps(context, ensure_ascii=False, sort_keys=True).encode("utf-8")
        ).hexdigest()
        target = workdir / "contexts" / f"{unit['id']}.json"
        atomic_write_json(target, context)
        # Compact view for host agents: no repeated outline digest, static rules kept
        # to one short line, and only asset paths (figure metadata stays in figures).
        compact: dict[str, Any] = {
            "section_id": unit["id"],
            "headings": unit["headings"],
            "goal": unit["goal"],
            "requirements_text": req_texts,
            "content_width_cm": round(width, 2),
            "public_meta": public_meta,
            "user_facts": facts,
            "allowed_asset_paths": [a["path"] for a in compact_assets],
            "figures": figures,
            "material_excerpts": excerpts,
            "source_warnings": warn_messages,
            "rules": [
                "仅输出 blocks/provenance/unresolved_questions；不得放 h1/pagebreak；有 subheadings 时必须用 h2/h3 原样写出。",
                "只用材料中的事实；不写待补占位，缺数据写描述性内容并记入 unresolved_questions；figure.path 必须来自 allowed_asset_paths。",
            ],
        }
        if subheadings:
            compact["subheadings"] = subheadings
        if budget:
            compact["budget"] = budget
        if notes:
            compact["asset_notes"] = notes
        atomic_write_json(workdir / "contexts" / f"{unit['id']}.compact.json", compact)
        out_paths.append(target)
    return out_paths


def _normalize_widths(blocks: list[dict[str, Any]], content_width_cm: float) -> list[dict[str, Any]]:
    result = copy.deepcopy(blocks)
    max_w = max(5.0, float(content_width_cm))
    for b in result:
        if b["type"] == "figure":
            w = b.get("width")
            b["width"] = round(min(14.0 if w is None else float(w), max_w), 2)
        elif b["type"] == "table" and b.get("widths") is not None:
            widths = [float(w) for w in b["widths"]]
            total = sum(widths)
            if total > max_w - 0.05:
                factor = (max_w - 0.1) / total
                widths = [round(w * factor, 3) for w in widths]
                diff = sum(widths) - (max_w - 0.1)
                if widths:
                    widths[-1] = round(max(0.1, widths[-1] - diff), 3)
                b["widths"] = widths
    return result


def validate_section_for_unit(
    unit: dict[str, Any],
    data: Any,
    *,
    allowed_assets: set[str] | list[str] | None = None,
    content_width_cm: float = 14.6,
) -> dict[str, Any]:
    errors: list[str] = []
    if not isinstance(data, dict):
        raise SpecValidationError(["$: 小节输出必须是 JSON 对象"])
    for key in set(data) - {"blocks", "provenance", "unresolved_questions"}:
        errors.append(f"$.{key}: 未知字段")
    blocks = data.get("blocks")
    subheadings = [
        str(h.get("text", "")).strip()
        for h in (unit.get("subheadings") or [])
        if isinstance(h, dict) and str(h.get("text", "")).strip()
    ]
    allowed_types = set(SECTION_CONTENT_TYPES)
    if subheadings:
        allowed_types.update(SECTION_SUBHEADING_TYPES)
    if not isinstance(blocks, list) or not blocks:
        errors.append("$.blocks: 必须是非空内容块数组")
    else:
        for i, b in enumerate(blocks):
            if not isinstance(b, dict) or b.get("type") not in allowed_types:
                t = b.get("type") if isinstance(b, dict) else None
                if subheadings:
                    msg = f"不允许 {t!r}；本小节 blocks 只允许 {', '.join(SECTION_CONTENT_TYPES + SECTION_SUBHEADING_TYPES)}（h2/h3 只能用于声明过的 subheadings，h1/pagebreak 由本地生成）"
                else:
                    msg = f"不允许 {t!r}；本小节 blocks 只允许 {', '.join(SECTION_CONTENT_TYPES)}（标题由大纲生成）"
                errors.append(f"$.blocks[{i}].type: {msg}")
        if subheadings and all(isinstance(b, dict) and b.get("type") in allowed_types for b in blocks):
            declared = set(subheadings)
            actual: list[str] = []
            for i, b in enumerate(blocks):
                if b.get("type") in SECTION_SUBHEADING_TYPES:
                    text = str(b.get("text", "")).strip()
                    if text not in declared:
                        errors.append(f"$.blocks[{i}].text: 子标题 {text!r} 不在本单元声明的 subheadings 中")
                    else:
                        actual.append(text)
            pos = 0
            for sub in subheadings:
                try:
                    idx = actual.index(sub, pos)
                except ValueError:
                    errors.append(f"$.blocks: 缺少声明的子标题 {sub!r}（必须在 blocks 中用 h2/h3 块原样写出）")
                    continue
                pos = idx + 1
    prov = data.get("provenance", {})
    if prov is not None and not isinstance(prov, dict):
        errors.append("$.provenance: 必须是对象")
    uq = data.get("unresolved_questions", [])
    if uq is not None and (not isinstance(uq, list) or not all(isinstance(x, str) for x in uq)):
        errors.append("$.unresolved_questions: 必须是字符串数组")

    if blocks and all(isinstance(b, dict) and b.get("type") in allowed_types for b in blocks):
        try:
            validate_spec_data({"sections": blocks})
        except SpecValidationError as exc:
            errors.extend(e.replace("$.sections", "$.blocks") for e in exc.errors)
        if allowed_assets is not None:
            allowed = set(allowed_assets)
            for i, b in enumerate(blocks):
                if b.get("type") == "figure" and b.get("path") not in allowed:
                    errors.append(f"$.blocks[{i}].path: 图片路径 {b.get('path')!r} 不在 allowed_assets 中，禁止编造图片文件")
    if errors:
        raise SpecValidationError(errors)

    normalized_blocks = _normalize_widths(blocks, content_width_cm)
    validate_spec_data({"sections": normalized_blocks})
    return {
        "blocks": normalized_blocks,
        "provenance": prov or {"mode": "unspecified"},
        "unresolved_questions": uq or [],
    }


def unresolved_source_issues(workdir: str | Path) -> list[str]:
    """List unread task/rubric source problems shared by write, check and compose."""
    workdir = Path(workdir)
    manifest_path = workdir / "manifest.json"
    if not manifest_path.is_file():
        return []
    manifest = read_json(manifest_path)
    issues = []
    for u in manifest.get("unresolved_pages", []):
        if {"task", "rubric"} & set(u.get("roles", [])):
            issues.append(f"{u['file']} 第{u['page']}页（{u.get('reason', '未读出文字')}）")
    for f in manifest.get("files", []):
        if (
            f["file"].lower().endswith(".pdf")
            and f.get("block_count", 0) == 0
            and f.get("unresolved_pages", 0) > 0
            and "personal" not in f.get("roles", [])
        ):
            label = f"{f['file']}（整份 PDF 未提取到文字）"
            if label not in issues:
                issues.append(label)
    return issues


def source_warnings(workdir: str | Path) -> list[dict[str, Any]]:
    """Non-blocking warnings (e.g. legacy Office conversion failed); surfaced to user/Agent."""
    workdir = Path(workdir)
    manifest_path = workdir / "manifest.json"
    if not manifest_path.is_file():
        return []
    manifest = read_json(manifest_path)
    result = []
    for w in manifest.get("warnings", []):
        if isinstance(w, dict) and w.get("message"):
            result.append({
                "file": redact_private_text(str(w.get("file", ""))),
                "type": w.get("type", "warning"),
                "message": redact_private_text(str(w["message"])),
            })
    return result


def _assert_sources_complete(workdir: Path, allow_incomplete_sources: bool) -> None:
    if allow_incomplete_sources:
        return
    issues = unresolved_source_issues(workdir)
    if issues:
        raise ValueError(
            "任务/评分 PDF 存在未识别页面，已阻止在缺失要求下盲写或合成报告：\n- "
            + "\n- ".join(issues[:10])
            + "\n请安装 Tesseract（及中文语言包）后重跑 ingest，或手动导出文字后放入材料目录；确认可忽略时由用户显式加 --allow-incomplete-sources。"
        )


def _vision_image_paths(workdir: Path, context: dict[str, Any], limit: int) -> list[tuple[dict[str, Any], Path]]:
    """Resolve selected figure files inside workdir for multimodal prompts."""
    if limit <= 0:
        return []
    root = workdir.resolve()
    result: list[tuple[dict[str, Any], Path]] = []
    for figure in context.get("figures", []):
        rel = str(figure.get("path", ""))
        if not rel:
            continue
        candidate = (root / rel).resolve()
        try:
            candidate.relative_to(root)
        except ValueError:
            continue
        if candidate.is_file() and candidate.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif"}:
            result.append((figure, candidate))
        if len(result) >= limit:
            break
    return result


_PLACEHOLDER_RE = re.compile(r"【\s*待(补充|填写|确认)|待补充真实实验数据")


def _assert_no_missing_placeholders(blocks: list[dict[str, Any]]) -> None:
    """Reject visible missing-data placeholders in newly generated section blocks."""

    def walk(value: Any) -> bool:
        if isinstance(value, str):
            return bool(_PLACEHOLDER_RE.search(value))
        if isinstance(value, list):
            return any(walk(item) for item in value)
        if isinstance(value, dict):
            return any(walk(v) for v in value.values())
        return False

    if walk(blocks):
        raise ValueError(
            "正文 blocks 中不得出现【待补充…】等缺失占位字样；请改用预期/规范/示例/原理的描述性表述把内容写完整，"
            "把缺少的真实数据写入 unresolved_questions（不进正文）。"
        )


def _section_hashes_path(workdir: Path) -> Path:
    return workdir / "section_hashes.json"


def _load_section_hashes(workdir: Path) -> dict[str, dict[str, str]]:
    path = _section_hashes_path(workdir)
    if not path.is_file():
        return {}
    try:
        data = read_json(path)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _canonical_section_bytes(data: dict[str, Any]) -> bytes:
    return (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def _section_staleness(unit_id: str, context_hash: str, section_file: Path, hashes: dict[str, dict[str, str]]) -> str:
    """Return fresh / stale / manual / unknown for an existing valid section."""
    record = hashes.get(unit_id)
    if not isinstance(record, dict) or not record.get("context_hash"):
        return "unknown"
    if record["context_hash"] == context_hash:
        return "fresh"
    current_sha = hashlib.sha256(section_file.read_bytes()).hexdigest()
    return "stale" if record.get("section_sha256") == current_sha else "manual"


def write_workspace(
    workdir: str | Path,
    llm_client: Any,
    *,
    force: bool = False,
    section_ids: list[str] | None = None,
    max_retries: int = 1,
    allow_incomplete_sources: bool = False,
    context_chars: int = 9000,
    vision: bool = False,
    vision_max_images: int = 4,
) -> dict[str, Any]:
    """Generate missing/selected sections via LLM with bounded per-section retries."""
    workdir = Path(workdir)
    if max_retries < 0:
        raise ValueError("max_retries 不能为负数")
    if vision_max_images < 0:
        raise ValueError("vision_max_images 不能为负数")
    _assert_sources_complete(workdir, allow_incomplete_sources)

    outline = read_json(workdir / "outline.json")
    validate_outline(outline)
    prepare_contexts(workdir, char_budget=context_chars)
    all_ids = [u["id"] for u in outline["sections"]]
    if section_ids is not None:
        unknown = [s for s in section_ids if s not in all_ids]
        if unknown:
            raise ValueError(f"未知 section ID：{', '.join(unknown)}")
        selected = set(section_ids)
        units = [u for u in outline["sections"] if u["id"] in selected]
    else:
        units = list(outline["sections"])

    schema = section_output_schema()
    system = (
        "你是实验报告小节撰写器。只输出符合 Schema 的 JSON 对象，不要 Markdown 代码围栏或解释。"
        "1) blocks 只能包含 p、plain、ref、bullets、table、figure、code；若 context 提供 subheadings，则必须且只能用 h2/h3 块原样写出这些子标题；严禁包含 h1 或 pagebreak（章标题由本地脚本按 headings 生成）；"
        "2) 只用 material_excerpts、figures、user_facts、public_meta 中的事实与数据。严禁编造测量值并声称是本人实测。缺少本人实测数据、截图或参数时，正文 blocks 里严禁出现【待补充…】等待补占位字样，也不要写“请用户填写”；改用基于材料、指导书示例或一般原理的描述性表述（预期现象、判定标准、操作要点、原因分析，或注明“按实验要求/参考示例/预期结果”的说明）把内容写完整充实，同时把缺少的真实数据写入 unresolved_questions（该字段不进入报告正文，由程序在对话里告知用户）；"
        "3) 语言自然、具体、像真实课程报告，围绕证据与现象分析，少写空洞套话；表格列数必须与表头一致；表格单元格里同样不要写待补占位；"
        "4) figures 是材料中与本节相关的公开图片及其图注、上下文（如拓扑图、接线图、步骤示意、命令截图）。写实验步骤、拓扑、接线、配置命令时必须依据 figures 的图注与上下文展开，不得忽略图片承载的信息而只写空泛步骤；"
        "5) figure 块的 path 只能取自 allowed_assets，优先使用 figures 中与本节直接对应的图，caption 用图注或准确描述；asset_notes 明确说明的图片也可使用；不得插入无关图片；"
        "6) 若本节是实验总结/心得体会，直接以完成实验的学生第一人称口吻写一段自然的心得（对原理与流程的理解、容易出错的细节与原因、解决问题的思路与收获），结合本实验具体内容写，不写待补心得占位，也不编造过于具体的虚构事故或他人评价；"
        "7) provenance 写 mode（user_data/local_material/analysis/needs_input）、source_block_ids（从〔来源 ...〕里提取的 blk_ 编号）和简短 notes。内部 blk_ 编号只放 provenance，不要写进正文。"
    )
    stats = {"generated": 0, "skipped": 0, "stale_rebuilt": 0, "stale_manual_kept": 0, "llm_calls": 0, "cached_responses": 0, "prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
    hashes = _load_section_hashes(workdir)
    for unit in units:
        target = workdir / "sections" / f"{unit['id']}.json"
        context = read_json(workdir / "contexts" / f"{unit['id']}.json")
        ctx_hash = str(context.get("context_hash", ""))
        allowed = {a["path"] for a in context.get("allowed_assets", [])}
        width = float(context.get("content_width_cm", 14.6))
        if target.exists() and not force:
            try:
                existing = read_json(target)
                validate_section_for_unit(unit, existing, allowed_assets=allowed, content_width_cm=width)
                staleness = _section_staleness(unit["id"], ctx_hash, target, hashes)
                if staleness == "manual":
                    stats["stale_manual_kept"] += 1
                    stats["skipped"] += 1
                    print(
                        f"提示：小节 {unit['id']} 的材料/大纲上下文已变化，但你手动修改过该小节，已保留；"
                        "如需按新材料重写请加 --force-sections。",
                        file=sys.stderr,
                    )
                    continue
                if staleness == "stale":
                    stats["stale_rebuilt"] += 1  # unmodified section: regenerate against fresh context
                else:
                    stats["skipped"] += 1
                    continue
            except ValueError:
                pass  # Corrupt or rule-breaking section file is regenerated, never trusted blindly.
        base_user = json.dumps(context, ensure_ascii=False)
        vision_figs = _vision_image_paths(workdir, context, vision_max_images) if vision else []
        last_errors: list[str] = []
        done = False
        for attempt in range(max_retries + 1):
            user = base_user
            if last_errors:
                # Do NOT resend the previous long invalid answer; only concise validator errors.
                user += "\n\n上一次输出未通过本地校验。不要解释，重新输出本小节完整 JSON。错误：\n- " + "\n- ".join(last_errors[:8])
            if vision_figs:
                content: Any = [{"type": "text", "text": user}]
                for figure, image_path in vision_figs:
                    encoded = base64.b64encode(image_path.read_bytes()).decode("ascii")
                    label = figure.get("caption") or "无图注"
                    content.append({"type": "text", "text": f"参考图片 {figure['path']}（{label}）："})
                    content.append({"type": "image_url", "image_url": {"url": f"data:image/png;base64,{encoded}"}})
                messages = [{"role": "system", "content": system}, {"role": "user", "content": content}]
            else:
                messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
            # Transport/LLMError intentionally aborts here; completed sections are already on disk
            # and a subsequent `write` resumes them. Only content/schema errors trigger bounded retries.
            result = llm_client.complete(_redact_messages(messages), schema=schema, purpose=f"section:{unit['id']}")
            if not getattr(result, "cached", False):
                stats["llm_calls"] += 1
            else:
                stats["cached_responses"] += 1
            stats["prompt_tokens"] += int(getattr(result, "prompt_tokens", 0) or 0)
            stats["completion_tokens"] += int(getattr(result, "completion_tokens", 0) or 0)
            stats["total_tokens"] += int(getattr(result, "total_tokens", 0) or 0)
            try:
                data = extract_json(result.text)
                normalized = validate_section_for_unit(
                    unit, data, allowed_assets=allowed, content_width_cm=width
                )
                _assert_no_missing_placeholders(normalized["blocks"])
                atomic_write_json(target, normalized)
                hashes[unit["id"]] = {
                    "context_hash": ctx_hash,
                    "section_sha256": hashlib.sha256(_canonical_section_bytes(normalized)).hexdigest(),
                }
                atomic_write_json(_section_hashes_path(workdir), hashes)
                stats["generated"] += 1
                done = True
                break
            except ValueError as exc:
                last_errors = exc.errors if isinstance(exc, SpecValidationError) else [str(exc)[:500]]
        if not done:
            error_file = workdir / "errors" / f"{unit['id']}.json"
            atomic_write_json(error_file, {"section_id": unit["id"], "errors": last_errors, "attempts": max_retries + 1})
            raise ValueError(
                f"小节 {unit['id']} 在最多 {max_retries + 1} 次生成后仍未通过校验（详情：{error_file}）。"
                "已写盘的其他小节不会重跑；修正 outline/上下文或重试命令即可续跑。"
            )
    return stats


def _section_char_count(blocks: list[dict[str, Any]]) -> int:
    """Approximate body characters used for page-budget hints (advisory only)."""
    total = 0
    for b in blocks:
        t = b.get("type")
        if t in ("p", "plain", "ref", "code"):
            total += len(str(b.get("text", "")))
        elif t == "bullets":
            total += sum(len(str(item)) for item in b.get("items", []) or [])
        elif t == "table":
            total += sum(len(str(c)) for c in (b.get("headers") or []))
            total += sum(len(str(c)) for row in (b.get("rows") or []) for c in row)
        elif t in ("h2", "h3"):
            total += len(str(b.get("text", "")))
    return total


def check_sections(workdir: str | Path) -> dict[str, Any]:
    """Validate present section files without requiring missing ones (Skill helper)."""
    workdir = Path(workdir)
    outline = read_json(workdir / "outline.json")
    validate_outline(outline)
    assets = read_json(workdir / "assets.json")
    allowed = {a["path"] for a in assets}
    width = _cover_content_width(workdir)
    missing: list[str] = []
    invalid: list[dict[str, Any]] = []
    stale: list[str] = []
    stale_manual: list[str] = []
    valid = 0
    char_counts: dict[str, int] = {}
    over_budget: list[dict[str, Any]] = []
    hashes = _load_section_hashes(workdir)
    for unit in outline["sections"]:
        path = workdir / "sections" / f"{unit['id']}.json"
        if not path.is_file():
            missing.append(unit["id"])
            continue
        try:
            data = read_json(path)
            normalized = validate_section_for_unit(
                unit, data, allowed_assets=allowed, content_width_cm=width
            )
            valid += 1
            ctx_file = workdir / "contexts" / f"{unit['id']}.json"
            ctx = read_json(ctx_file) if ctx_file.is_file() else {}
            ctx_hash = str(ctx.get("context_hash", ""))
            chars = _section_char_count(normalized["blocks"])
            char_counts[unit["id"]] = chars
            budget = ctx.get("budget") if isinstance(ctx.get("budget"), dict) else None
            if budget and budget.get("max_chars") and chars > int(budget["max_chars"]):
                over_budget.append({
                    "section_id": unit["id"],
                    "char_count": chars,
                    "target_chars": budget.get("target_chars"),
                    "max_chars": budget.get("max_chars"),
                })
            staleness = _section_staleness(unit["id"], ctx_hash, path, hashes)
            if staleness == "stale":
                stale.append(unit["id"])
            elif staleness == "manual":
                stale_manual.append(unit["id"])
        except (ValueError, json.JSONDecodeError) as exc:
            errs = exc.errors[:5] if isinstance(exc, SpecValidationError) else [str(exc)[:500]]
            invalid.append({"section_id": unit["id"], "errors": errs})
    source_issues = unresolved_source_issues(workdir)
    return {
        "total": len(outline["sections"]),
        "valid": valid,
        "missing": missing,
        "invalid": invalid,
        "source_issues": source_issues,
        "stale": stale,
        "stale_manual": stale_manual,
        "char_counts": char_counts,
        "over_budget": over_budget,
        "warnings": source_warnings(workdir),
        "complete": not missing and not invalid and not source_issues,
    }


def compose_workspace(
    workdir: str | Path,
    output_json: str | Path | None = None,
    *,
    cover: str | Path | None = None,
    meta_overrides: dict[str, Any] | None = None,
    style_overrides: dict[str, Any] | None = None,
    allow_incomplete_sources: bool = False,
) -> Path:
    """Compose validated section files into a self-contained report.json (0 LLM)."""
    workdir = Path(workdir).resolve()
    _assert_sources_complete(workdir, allow_incomplete_sources)
    outline = read_json(workdir / "outline.json")
    validate_outline(outline)
    assets = read_json(workdir / "assets.json")
    allowed = {a["path"] for a in assets}
    explicit_cover_for_width = str(Path(cover).resolve()) if cover is not None else None
    width = _cover_content_width(workdir, explicit_cover_for_width)

    unit_data = []
    missing = []
    for unit in outline["sections"]:
        path = workdir / "sections" / f"{unit['id']}.json"
        if not path.is_file():
            missing.append(unit["id"])
            continue
        try:
            data = read_json(path)
        except ValueError as exc:
            raise ValueError(f"小节文件不是合法 JSON：{path}（{exc}）") from exc
        try:
            normalized = validate_section_for_unit(
                unit, data, allowed_assets=allowed, content_width_cm=width
            )
        except SpecValidationError as exc:
            raise ValueError(f"小节 {unit['id']} 校验失败：\n- " + "\n- ".join(exc.errors[:8])) from exc
        unit_data.append((unit, normalized))
    if missing:
        raise ValueError(f"还缺少 {len(missing)} 个小节文件，无法合成完整报告：{', '.join(missing[:15])}。请先运行 write 或让 Skill 写齐后执行 check-sections。")

    out_path = (Path(output_json).resolve() if output_json is not None else workdir / "report.json")
    out_dir = out_path.parent
    out_dir.mkdir(parents=True, exist_ok=True)

    # Copy only referenced assets next to report.json so paths stay relative and portable.
    referenced = {
        b["path"]
        for _, d in unit_data
        for b in d["blocks"]
        if b["type"] == "figure"
    }
    for rel in sorted(referenced):
        rel_p = Path(rel)
        if rel_p.is_absolute() or ".." in rel_p.parts:
            raise ValueError(f"非法资产相对路径：{rel}")
        src = (workdir / rel_p).resolve()
        dst = (out_dir / rel_p).resolve()
        if not src.is_file():
            raise FileNotFoundError(f"缺少引用的资产文件：{src}")
        if src != dst:
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)

    layout = dict(outline.get("layout") or {})
    merged_blocks: list[dict[str, Any]] = []
    prev_heads: list[tuple[int, str]] = []
    for unit, d in unit_data:
        heads = [(h["level"], h["text"].strip()) for h in unit["headings"]]
        common = 0
        for a, b in zip(prev_heads, heads):
            if a != b:
                break
            common += 1
        for level, text in heads[common:]:
            block: dict[str, Any] = {"type": f"h{level}", "text": text}
            if level == 1 and isinstance(layout.get("h1_page_break"), bool):
                block["page_break"] = layout["h1_page_break"]
            merged_blocks.append(block)
        merged_blocks.extend(copy.deepcopy(d["blocks"]))
        prev_heads = heads

    student_raw = read_json(workdir / "student.json") if (workdir / "student.json").is_file() else {}
    student_cover = str(student_raw.get("cover") or "")
    outline_cover = str(outline.get("cover") or "")
    meta = dict(outline.get("meta") or {})
    for k, v in student_raw.items():
        if k != "cover" and v is not None and v != "":
            meta[k] = v
    if meta_overrides:
        meta.update(meta_overrides)
    style = dict(outline.get("style") or {})
    if style_overrides:
        style.update(style_overrides)

    spec: dict[str, Any] = {
        "output": str(outline.get("output") or "report.docx"),
        "meta": meta,
        "sections": merged_blocks,
    }
    if style:
        spec["style"] = style

    chosen_cover = None
    if cover is not None:
        chosen_cover = Path(cover).resolve()
    elif student_cover:
        p = Path(student_cover)
        chosen_cover = (p if p.is_absolute() else workdir / p).resolve()
    elif outline_cover:
        p = Path(outline_cover)
        chosen_cover = (p if p.is_absolute() else workdir / p).resolve()
    if chosen_cover is not None:
        if not chosen_cover.is_file():
            raise FileNotFoundError(f"封面模板不存在：{chosen_cover}")
        try:
            rel_cover = os.path.relpath(chosen_cover, out_dir).replace(os.sep, "/")
        except ValueError:
            rel_cover = str(chosen_cover)
        spec["cover"] = rel_cover

    # Optional outline cover paragraph count is honored if present.
    if "cover_paragraphs" in outline:
        spec["cover_paragraphs"] = outline["cover_paragraphs"]
    validate_spec_data(spec)
    atomic_write_json(out_path, spec)

    provenance = {
        "note": "本文件记录各小节来源线索与待确认问题；provenance 部分来自模型自报，交付前必须由使用者对照真实实验核实。报告正文中的待补占位不会被自动删除。",
        "unresolved_total": sum(len(d["unresolved_questions"]) for _, d in unit_data),
        "units": [
            {
                "section_id": unit["id"],
                "headings": unit["headings"],
                "provenance": d["provenance"],
                "unresolved_questions": d["unresolved_questions"],
            }
            for unit, d in unit_data
        ],
    }
    atomic_write_json(out_dir / f"{out_path.stem}_provenance.json", provenance)
    return out_path


def finalize_workspace(
    workdir: str | Path,
    *,
    output_json: str | Path | None = None,
    docx_path: str | Path | None = None,
    pdf: bool = False,
    cover: str | Path | None = None,
    meta_overrides: dict[str, Any] | None = None,
    style_overrides: dict[str, Any] | None = None,
    allow_incomplete_sources: bool = False,
    min_body_pages: int | None = None,
    max_body_pages: int | None = None,
    cover_pages: int | None = None,
    numbering: str | None = None,
    node: str | None = None,
    kit_cli: str | None = None,
    page_count: int | None = None,
    skip_check: bool = False,
) -> dict[str, Any]:
    """One-shot local finalize: compose -> validate/build -> check-report (0 LLM).

    Layout defaults (page budget, cover pages, numbering) and style come from
    ``outline.json`` so the caller does not have to repeat them on every rebuild.
    """
    workdir = Path(workdir).resolve()
    outline = read_json(workdir / "outline.json")
    validate_outline(outline)
    layout = dict(outline.get("layout") or {})
    report_json = compose_workspace(
        workdir,
        output_json=output_json,
        cover=cover,
        meta_overrides=meta_overrides,
        style_overrides=style_overrides,
        allow_incomplete_sources=allow_incomplete_sources,
    )
    spec = read_json(report_json)
    if docx_path is not None:
        docx_target = Path(docx_path).resolve()
    else:
        docx_target = (report_json.parent / str(outline.get("output") or "report.docx")).resolve()
    from .spec import build_from_spec

    build_result = build_from_spec(report_json, output=docx_target, pdf=pdf)
    result: dict[str, Any] = {
        "ok": True,
        "workdir": str(workdir),
        "report_json": str(report_json),
        "docx": str(build_result.docx),
        "pdf": str(build_result.pdf) if build_result.pdf else None,
        "missing_placeholders": sorted(getattr(build_result, "missing_placeholders", set()) or set()),
        "check_report": None,
    }
    if not skip_check:
        from .check_report import check_report

        min_p = min_body_pages if min_body_pages is not None else layout.get("min_body_pages")
        max_p = max_body_pages if max_body_pages is not None else layout.get("max_body_pages")
        default_cover_pages = 1 if spec.get("cover") else 0
        cp = cover_pages if cover_pages is not None else int(layout.get("cover_pages", default_cover_pages))
        num = numbering or str(layout.get("numbering") or "global")
        check = check_report(
            build_result.docx,
            spec_path=report_json,
            min_body_pages=min_p,
            max_body_pages=max_p,
            cover_pages=cp,
            numbering=num,
            page_count=page_count,
            node=node,
            kit_cli=kit_cli,
        )
        result["check_report"] = check
        result["ok"] = bool(check.get("ok"))
    prov = report_json.with_name(report_json.stem + "_provenance.json")
    unresolved: list[str] = []
    if prov.is_file():
        prov_data = read_json(prov)
        unresolved = [
            str(q)
            for unit in prov_data.get("units", [])
            for q in (unit.get("unresolved_questions") or [])
        ]
    result["provenance"] = str(prov)
    result["unresolved_total"] = len(unresolved)
    result["unresolved_questions"] = unresolved
    return result


def draft_workspace(
    input_dir: str | Path,
    workdir: str | Path,
    llm_client: Any | None = None,
    *,
    output_json: str | Path | None = None,
    local_outline: bool = False,
    plan_only: bool = False,
    force_outline: bool = False,
    force_sections: bool = False,
    max_retries: int = 1,
    allow_incomplete_sources: bool = False,
    enable_ocr: bool = True,
    extra_instructions: str = "",
    vision: bool = False,
    vision_max_images: int = 4,
    ocr_backend: str = "auto",
) -> dict[str, Any]:
    """One-command pipeline, resumable at outline and per-section boundaries."""
    ingest = ingest_workspace(input_dir, workdir, enable_ocr=enable_ocr, ocr_backend=ocr_backend)
    workdir = Path(workdir)
    if local_outline:
        outline = make_local_outline(workdir, force=force_outline)
        mode = "local_outline"
    else:
        if llm_client is None:
            raise ValueError("非本地大纲模式需要模型客户端；或使用 --local-outline")
        outline = plan_workspace(workdir, llm_client, force=force_outline, extra_instructions=extra_instructions)
        mode = "llm_outline"
    context_paths = prepare_contexts(workdir)
    if plan_only:
        return {
            "workdir": workdir,
            "stage": "plan_only",
            "outline_mode": mode,
            "sections": len(outline["sections"]),
            "contexts": len(context_paths),
            "ingest": ingest,
        }
    if llm_client is None:
        raise ValueError("正文生成需要模型客户端；如果只想本地建大纲并使用宿主 Agent 写作，请用 --plan-only --local-outline")
    write_stats = write_workspace(
        workdir,
        llm_client,
        force=force_sections,
        max_retries=max_retries,
        allow_incomplete_sources=allow_incomplete_sources,
        vision=vision,
        vision_max_images=vision_max_images,
    )
    out = compose_workspace(
        workdir,
        output_json=output_json,
        allow_incomplete_sources=allow_incomplete_sources,
    )
    return {
        "workdir": workdir,
        "report_json": out,
        "outline_mode": mode,
        "outline_sections": len(outline["sections"]),
        "ingest": ingest,
        "write": write_stats,
    }
