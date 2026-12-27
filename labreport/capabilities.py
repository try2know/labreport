"""Machine-readable capability/environment summary for host agents.

One ``labreport capabilities --json`` call replaces ad-hoc probing of the
project source, default styles, page-count backends and command syntax.  It
does not call any model and does not touch user materials.
"""
from __future__ import annotations

import os
import platform
import shutil
import sys
from dataclasses import fields
from pathlib import Path
from typing import Any

from .styles import StyleProfile

# Style preset matching the common Chinese lab-report requirement
# (小四 12pt / 1.5 倍行距 / 首行缩进 24pt / H1 16pt / H2 14pt / H3 12pt).
STYLE_PRESET_CN_REPORT = {
    "body_size": 12.0,
    "body_line_spacing": 1.5,
    "body_first_line_indent": 24.0,
    "h1_size": 16.0,
    "h2_size": 14.0,
    "h3_size": 12.0,
    "h1_space_before": 6.0,
    "h1_space_after": 6.0,
    "h2_space_before": 6.0,
    "h2_space_after": 3.0,
    "h3_space_before": 6.0,
    "h3_space_after": 3.0,
    "heading_line_spacing": 1.2,
    "caption_space_before": 2.0,
    "caption_space_after": 4.0,
}

_KIT_CANDIDATES = (
    (
        "D:/dsh/resources/runtime/primary-runtime/dependencies/node/bin/node.exe",
        "D:/dsh/resources/app.asar.unpacked/dsh/node_modules/@deepseek-ai/libreoffice-kit/lib/cli.js",
    ),
)


def discover_kit(node: str | None = None, kit_cli: str | None = None) -> tuple[str | None, str | None]:
    """Locate LibreOffice Kit via explicit args, env vars, or DSH defaults."""
    node = node or os.environ.get("LABREPORT_NODE")
    kit_cli = kit_cli or os.environ.get("LABREPORT_LIBREOFFICE_KIT_CLI")
    if node and kit_cli and Path(node).is_file() and Path(kit_cli).is_file():
        return str(node), str(kit_cli)
    for n, k in _KIT_CANDIDATES:
        if Path(n).is_file() and Path(k).is_file():
            return n, k
    return None, None


def build_capabilities() -> dict[str, Any]:
    from . import __version__

    profile = StyleProfile()
    node, kit_cli = discover_kit()
    soffice = shutil.which("soffice") or shutil.which("libreoffice")
    check_cmd = (
        'python -m labreport check-report "OUT_DOCX" --spec "REPORT_JSON" --json'
    )
    if node and kit_cli:
        check_cmd += f' --node "{node}" --kit-cli "{kit_cli}"'
    return {
        "version": __version__,
        "python": sys.version.split()[0],
        "platform": platform.system(),
        "commands": [
            "ingest", "outline", "plan", "context", "write", "check-sections",
            "compose", "finalize", "check-report", "build", "validate", "doctor",
            "capabilities",
        ],
        "style_defaults": {f.name: getattr(profile, f.name) for f in fields(profile)},
        "style_presets": {"cn_report_12pt": dict(STYLE_PRESET_CN_REPORT)},
        "report_json": {
            "top_level_fields": ["output", "meta", "sections", "style", "cover", "cover_paragraphs"],
            "sections_is_flat_block_list": True,
            "block_types": [
                "h1", "h2", "h3", "p", "plain", "ref", "bullets",
                "table", "figure", "code", "pagebreak",
            ],
            "h1_page_break_default": True,
            "paths_relative_to": "report.json 所在目录",
        },
        "outline": {
            "local_default_layout": {"h1_page_break": False},
            "layout_fields": [
                "min_body_pages", "max_body_pages", "target_body_pages",
                "cover_pages", "numbering", "h1_page_break",
            ],
            "merged_chapters": (
                "多章文档中，同一 H1 下的多个 H2 会合并为一个写作单元；"
                "context 会给出 subheadings，section 的 blocks 必须用 h2/h3 原样写出这些子标题。"
            ),
            "budget": "context.budget 给出 target_chars/max_chars；check-sections.over_budget 列出超限小节（约 850 字/页）。",
        },
        "cover": {
            "default": "none（不传 cover 时正文从第 1 页开始，页码从 1 起）",
            "placeholder_syntax": "{{key}}",
            "title_page_field": "titlePg（有封面时封面不显示页码）",
        },
        "page_numbering": {
            "no_cover": "正文页码从 1 开始",
            "with_cover": "封面不显示页码，正文从 1 开始",
        },
        "page_count": {
            "soffice_available": bool(soffice),
            "libreoffice_kit_available": bool(node and kit_cli),
            "node": node,
            "kit_cli": kit_cli,
            "env_vars": ["LABREPORT_NODE", "LABREPORT_LIBREOFFICE_KIT_CLI", "SOFFICE"],
        },
        "check_report": {
            "command": check_cmd,
            "auto_detects_kit": True,
            "checks": [
                "总页数/正文页数", "页码域与 titlePg", "H1/H2/H3 是否齐全",
                "表/图数量", "题注、正文引用与连续编号", "占位符",
                "正文/标题字体字号行距首行缩进", "DOCX 元数据默认值",
            ],
            "not_checked": "语义/事实正确性（如数值是否抄错、题注口径是否准确）",
        },
        "contexts": {
            "full": "contexts/<id>.json",
            "compact": "contexts/<id>.compact.json（宿主 Agent 优先读取）",
            "figures_note": "figures 已含图注与上下文；默认只看文字，必要时才看 1–4 张图片",
        },
        "prohibited": [
            "Microsoft Word/COM 或 office-export-pdf 导出页数",
            "读取 labreport/ 项目源码来确认默认样式/命令行为（用 capabilities）",
            "在 check-report ok=true 后继续渲染 PDF/逐页看页面图",
            "未报版面 issue 时 read_image 查看渲染页",
            "把多章拆成大量独立小节；不要读 blocks.json 全文或全部 contexts",
        ],
        "limits": {
            "visual_pages_only_when_flagged": 2,
            "local_stages_llm_tokens": 0,
        },
    }
