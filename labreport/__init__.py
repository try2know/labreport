"""LabReport: generate Chinese lab / course-design reports from a DOCX cover."""
from __future__ import annotations

from .builder import Report
from .capabilities import build_capabilities
from .check_report import check_report
from .diagrams import Canvas, find_cjk_font
from .draft import (
    compose_workspace,
    draft_workspace,
    finalize_workspace,
    validate_outline,
    validate_section_for_unit,
)
from .json_schema import SpecValidationError, report_json_schema, validate_spec_data
from .llm import LLMConfig
from .spec import BuildResult, build_from_spec, check_spec_file
from .styles import StyleProfile

__version__ = "0.2.6"

__all__ = [
    "BuildResult",
    "Canvas",
    "LLMConfig",
    "Report",
    "SpecValidationError",
    "StyleProfile",
    "build_capabilities",
    "build_from_spec",
    "check_report",
    "check_spec_file",
    "compose_workspace",
    "draft_workspace",
    "finalize_workspace",
    "find_cjk_font",
    "report_json_schema",
    "validate_outline",
    "validate_section_for_unit",
    "validate_spec_data",
    "__version__",
]
