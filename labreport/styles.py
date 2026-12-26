"""Typography defaults for Chinese lab / course-design reports."""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, fields
from typing import Any

from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.shared import Pt

from .utils import get_or_add_style, set_style_font

STYLE_BODY = "LR Body"
STYLE_CAPTION = "LR Caption"
STYLE_TABLE = "LR Table"
STYLE_CODE = "LR Code"


@dataclass(frozen=True)
class StyleProfile:
    """Configurable font/size settings.

    Defaults follow the common Chinese course-design requirement used by the
    project this tool was extracted from: 一级标题黑体三号居中、二级标题黑体四号、
    正文宋体五号、1.5 倍行距、英文 Times New Roman、首行缩进 2 字符。
    """

    body_font: str = "宋体"
    latin_font: str = "Times New Roman"
    heading_font: str = "黑体"
    code_font: str = "Consolas"

    body_size: float = 10.5
    body_line_spacing: float = 1.5
    body_first_line_indent: float = 21.0
    heading_line_spacing: float = 1.5

    h1_size: float = 16.0
    h2_size: float = 14.0
    h3_size: float = 12.0
    h1_space_before: float = 12.0
    h1_space_after: float = 12.0
    h2_space_before: float = 10.0
    h2_space_after: float = 4.0
    h3_space_before: float = 8.0
    h3_space_after: float = 3.0

    caption_size: float = 9.0
    caption_space_before: float = 4.0
    caption_space_after: float = 8.0
    table_size: float = 9.0
    code_size: float = 8.5
    inline_code_size: float = 9.5

    code_background: str = "F2F2F2"
    table_header_fill: str = "E7EEF7"
    table_border_color: str = "808080"

    body_justify: bool = True
    left_align_long_code: bool = True
    long_code_threshold: int = 12

    @classmethod
    def from_dict(cls, values: Mapping[str, Any] | None) -> "StyleProfile":
        if not values:
            return cls()
        if not isinstance(values, Mapping):
            raise TypeError("[style] 必须是一个表 / mapping")
        known = {item.name: item for item in fields(cls)}
        kwargs: dict[str, Any] = {}
        for key, raw in values.items():
            if key not in known:
                raise ValueError(
                    f"未知的样式配置项: {key!r}；可用项: {', '.join(known)}"
                )
            default = known[key].default
            if isinstance(default, bool):
                value = bool(raw)
            elif isinstance(default, int):
                value = int(raw)
            elif isinstance(default, float):
                value = float(raw)
            else:
                value = str(raw)
            kwargs[key] = value
        return cls(**kwargs)


def apply_styles(doc, profile: StyleProfile | None = None) -> None:
    """Create/update the document styles used by :class:`Report`."""
    profile = profile or StyleProfile()

    body = get_or_add_style(doc, STYLE_BODY)
    set_style_font(body, profile.latin_font, profile.body_font, profile.body_size)
    pf = body.paragraph_format
    pf.alignment = (
        WD_ALIGN_PARAGRAPH.JUSTIFY if profile.body_justify else WD_ALIGN_PARAGRAPH.LEFT
    )
    pf.line_spacing = profile.body_line_spacing
    pf.space_before = Pt(0)
    pf.space_after = Pt(0)
    pf.first_line_indent = Pt(profile.body_first_line_indent)
    pf.keep_with_next = False

    for level, size, before, after in (
        (1, profile.h1_size, profile.h1_space_before, profile.h1_space_after),
        (2, profile.h2_size, profile.h2_space_before, profile.h2_space_after),
        (3, profile.h3_size, profile.h3_space_before, profile.h3_space_after),
    ):
        style = get_or_add_style(doc, f"Heading {level}")
        set_style_font(style, profile.latin_font, profile.heading_font, size)
        pf = style.paragraph_format
        pf.alignment = (
            WD_ALIGN_PARAGRAPH.CENTER if level == 1 else WD_ALIGN_PARAGRAPH.LEFT
        )
        pf.line_spacing = profile.heading_line_spacing
        pf.space_before = Pt(before)
        pf.space_after = Pt(after)
        pf.first_line_indent = Pt(0)
        pf.keep_with_next = True

    caption = get_or_add_style(doc, STYLE_CAPTION)
    set_style_font(caption, profile.latin_font, profile.body_font, profile.caption_size)
    pf = caption.paragraph_format
    pf.alignment = WD_ALIGN_PARAGRAPH.CENTER
    pf.line_spacing = 1.0
    pf.space_before = Pt(profile.caption_space_before)
    pf.space_after = Pt(profile.caption_space_after)
    pf.first_line_indent = Pt(0)

    table = get_or_add_style(doc, STYLE_TABLE)
    set_style_font(table, profile.latin_font, profile.body_font, profile.table_size)
    pf = table.paragraph_format
    pf.alignment = WD_ALIGN_PARAGRAPH.LEFT
    pf.line_spacing = 1.0
    pf.space_before = Pt(0)
    pf.space_after = Pt(0)
    pf.first_line_indent = Pt(0)

    code = get_or_add_style(doc, STYLE_CODE)
    set_style_font(code, profile.code_font, profile.body_font, profile.code_size)
    pf = code.paragraph_format
    pf.alignment = WD_ALIGN_PARAGRAPH.LEFT
    pf.line_spacing = 1.0
    pf.space_before = Pt(0)
    pf.space_after = Pt(0)
    pf.first_line_indent = Pt(0)
