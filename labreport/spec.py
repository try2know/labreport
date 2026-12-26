"""Load a report specification and build it with :class:`labreport.builder.Report`."""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .builder import Report
from .json_schema import (
    BLOCK_FIELDS,
    TOP_LEVEL_KEYS,
    SpecValidationError,
    report_json_schema,
    validate_spec_data,
)
from .pdf import export_pdf

__all__ = [
    "BLOCK_FIELDS",
    "TOP_LEVEL_KEYS",
    "BuildResult",
    "CheckResult",
    "SpecValidationError",
    "build_from_spec",
    "check_spec_file",
    "load_spec",
    "report_json_schema",
    "validate_spec_data",
]


@dataclass
class BuildResult:
    docx: Path
    pdf: Path | None
    missing_placeholders: set[str]


@dataclass
class CheckResult:
    """Summary of an in-memory spec check; no output file is written."""

    blocks: int
    tables: int
    figures: int
    missing_placeholders: set[str]


@dataclass
class _Assembled:
    report: Report
    output: Path
    blocks: int
    tables: int
    figures: int


def load_spec(path: str | Path) -> dict[str, Any]:
    """Read a .toml / .json / (optional) .yaml content spec."""
    path = Path(path)
    if not path.is_file():
        raise FileNotFoundError(f"找不到内容规范文件：{path}")
    suffix = path.suffix.lower()
    if suffix == ".toml":
        try:
            import tomllib
        except ImportError:  # Python < 3.11
            import tomli as tomllib  # type: ignore[no-redef]
        with path.open("rb") as file:
            data = tomllib.load(file)
    elif suffix == ".json":
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    elif suffix in (".yaml", ".yml"):
        try:
            import yaml
        except ImportError as exc:
            raise ImportError(
                "读取 YAML 需要 PyYAML，请执行 pip install -e \".[yaml]\" "
                "或 pip install PyYAML"
            ) from exc
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8-sig"))
        except yaml.YAMLError as exc:
            raise ValueError(f"YAML 语法错误：{exc}") from exc
    else:
        raise ValueError(
            f"不支持的内容规范格式 {suffix!r}；可用 .toml、.json、.yaml/.yml"
        )
    if not isinstance(data, dict):
        raise ValueError("内容规范顶层必须是一个表 / JSON object")
    return data


def _require(block: dict[str, Any], key: str, index: int) -> Any:
    if key not in block:
        raise ValueError(
            f"第 {index} 个内容块（type={block.get('type')!r}）缺少字段 {key!r}"
        )
    return block[key]


def _assemble_spec(
    spec_path: str | Path,
    *,
    output: str | Path | None = None,
    cover: str | Path | None = None,
    keep_cover_paragraphs: int | None = None,
) -> _Assembled:
    """Validate and assemble in memory, without saving DOCX or exporting PDF."""
    spec_path = Path(spec_path)
    spec = load_spec(spec_path)
    validate_spec_data(spec)
    base = spec_path.resolve().parent
    sections = spec["sections"]

    meta = spec.get("meta") or {}
    style = spec.get("style") or {}
    if cover is not None:
        cover_path: str | Path | None = cover
    elif spec.get("cover"):
        cover_path = base / spec["cover"]
    else:
        cover_path = None
    no_cover = cover_path is None
    keep = (
        keep_cover_paragraphs
        if keep_cover_paragraphs is not None
        else spec.get("cover_paragraphs")
    )

    report = Report(
        cover=cover_path,
        no_cover=no_cover,
        meta=meta,
        style=style,
        keep_cover_paragraphs=keep,
    )

    for index, block in enumerate(sections, start=1):
        kind = block["type"]
        if kind == "h1":
            report.h1(_require(block, "text", index), page_break=block.get("page_break"))
        elif kind == "h2":
            report.h2(_require(block, "text", index))
        elif kind == "h3":
            report.h3(_require(block, "text", index))
        elif kind == "p":
            report.p(_require(block, "text", index))
        elif kind == "plain":
            report.plain(_require(block, "text", index))
        elif kind == "ref":
            report.ref(_require(block, "text", index))
        elif kind == "bullets":
            report.bullets(_require(block, "items", index))
        elif kind == "table":
            report.table(
                block.get("caption"),
                block["headers"],
                block["rows"],
                block.get("widths"),
            )
        elif kind == "figure":
            raw_width = block.get("width")
            width = 14.0 if raw_width is None else float(raw_width)
            report.figure(
                base / block["path"],
                block.get("caption"),
                width=width,
            )
        elif kind == "code":
            report.code(_require(block, "text", index))
        elif kind == "pagebreak":
            report.page_break()

    if output is None:
        out = base / spec.get("output", "report.docx")
    else:
        out = Path(output)
    return _Assembled(
        report=report,
        output=out,
        blocks=len(sections),
        tables=sum(b["type"] == "table" for b in sections),
        figures=sum(b["type"] == "figure" for b in sections),
    )


def build_from_spec(
    spec_path: str | Path,
    *,
    output: str | Path | None = None,
    cover: str | Path | None = None,
    pdf: bool = False,
    keep_cover_paragraphs: int | None = None,
) -> BuildResult:
    """Build a DOCX from *spec_path* and optionally export a PDF.

    Paths inside the spec (cover, figures, output) are resolved relative to the
    spec file. CLI overrides (``output`` / ``cover``) use normal working-dir
    semantics, which is what command line users expect.
    """
    assembled = _assemble_spec(
        spec_path,
        output=output,
        cover=cover,
        keep_cover_paragraphs=keep_cover_paragraphs,
    )
    assembled.report.save(assembled.output)
    pdf_path = export_pdf(assembled.output) if pdf else None
    return BuildResult(
        docx=assembled.output,
        pdf=pdf_path,
        missing_placeholders=assembled.report.missing_placeholders,
    )


def check_spec_file(
    spec_path: str | Path,
    *,
    cover: str | Path | None = None,
    keep_cover_paragraphs: int | None = None,
) -> CheckResult:
    """Run schema and builder checks in memory without writing DOCX or PDF."""
    assembled = _assemble_spec(
        spec_path,
        cover=cover,
        keep_cover_paragraphs=keep_cover_paragraphs,
    )
    return CheckResult(
        blocks=assembled.blocks,
        tables=assembled.tables,
        figures=assembled.figures,
        missing_placeholders=assembled.report.missing_placeholders,
    )
