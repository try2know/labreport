"""Tiny Pillow-based helpers for architecture diagrams and flowcharts.

The helpers deliberately stay unfancy: draw boxes, diamonds, arrows and labels,
then save a PNG/JPEG that can be embedded with ``Report.figure``. They are
optional; plain matplotlib or draw.io images work just as well.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Iterable, Sequence

from PIL import Image, ImageDraw, ImageFont

PALETTE = {
    "text": (30, 30, 30),
    "line": (70, 70, 70),
    "background": (255, 255, 255),
    "qt": (227, 240, 255),
    "hi": (231, 247, 231),
    "stm": (255, 242, 224),
    "periph": (243, 243, 243),
    "decision": (255, 248, 214),
    "process": (232, 241, 251),
    "outline": (90, 110, 140),
    "decision_outline": (120, 100, 60),
}


def find_cjk_font() -> str:
    """Locate a CJK-capable TTF/OTF for diagram labels.

    Override with the ``LABREPORT_FONT`` environment variable when your system
    stores fonts in a non-standard place.
    """
    env = os.environ.get("LABREPORT_FONT")
    if env:
        path = Path(env)
        if path.is_file():
            return str(path)
        raise FileNotFoundError(f"LABREPORT_FONT 指向的文件不存在：{path}")

    candidates = [
        # Windows
        r"C:\Windows\Fonts\simhei.ttf",
        r"C:\Windows\Fonts\msyh.ttc",
        r"C:\Windows\Fonts\simsun.ttc",
        # macOS
        "/System/Library/Fonts/PingFang.ttc",
        "/System/Library/Fonts/STHeiti Light.ttc",
        "/System/Library/Fonts/Songti.ttc",
        # Linux (fonts-noto-cjk / wqy)
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/opentype/noto/NotoSansCJKsc-Regular.otf",
        "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
        "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
        "/usr/share/fonts/truetype/droid/DroidSansFallbackFull.ttf",
    ]
    for candidate in candidates:
        if Path(candidate).is_file():
            return candidate
    raise FileNotFoundError(
        "找不到可用的中文字体。Linux 可安装 fonts-noto-cjk，"
        "或通过环境变量 LABREPORT_FONT 指定字体文件。"
    )


class Canvas:
    """A small drawing surface with Chinese-label-friendly primitives."""

    def __init__(
        self,
        width: int,
        height: int,
        *,
        font_path: str | Path | None = None,
        background=PALETTE["background"],
    ) -> None:
        self.width = int(width)
        self.height = int(height)
        self.image = Image.new("RGB", (self.width, self.height), background)
        self.draw = ImageDraw.Draw(self.image)
        self.font_path = str(font_path) if font_path else find_cjk_font()
        self._fonts: dict[int, ImageFont.FreeTypeFont] = {}

    # --------------------------------------------------------------- primitives
    def font(self, size: int) -> ImageFont.FreeTypeFont:
        size = int(size)
        if size not in self._fonts:
            self._fonts[size] = ImageFont.truetype(self.font_path, size)
        return self._fonts[size]

    def text(
        self,
        x: float,
        y: float,
        text: str,
        *,
        size: int = 24,
        anchor: str = "mm",
        align: str = "center",
        fill=None,
        spacing: int = 8,
    ) -> None:
        self.draw.multiline_text(
            (x, y),
            str(text),
            font=self.font(size),
            fill=fill or PALETTE["text"],
            anchor=anchor,
            align=align,
            spacing=spacing,
        )

    def box(
        self,
        x: float,
        y: float,
        w: float,
        h: float,
        text: str | None = None,
        *,
        title: str | None = None,
        fill=PALETTE["process"],
        outline=PALETTE["outline"],
        radius: int = 18,
        width: int = 3,
        title_size: int = 32,
        text_size: int = 24,
        text_gap: int = 22,
        title_color=None,
        text_color=None,
    ) -> None:
        self.draw.rounded_rectangle(
            (x, y, x + w, y + h),
            radius=radius,
            fill=fill,
            outline=outline,
            width=width,
        )
        if title is not None:
            self.text(
                x + w / 2,
                y + 36,
                title,
                size=title_size,
                fill=title_color or PALETTE["text"],
            )
            if text:
                self.text(
                    x + w / 2,
                    y + h / 2 + text_gap,
                    text,
                    size=text_size,
                    fill=text_color or PALETTE["text"],
                )
        elif text:
            self.text(
                x + w / 2,
                y + h / 2,
                text,
                size=text_size,
                fill=text_color or PALETTE["text"],
            )

    def diamond(
        self,
        cx: float,
        cy: float,
        half_width: float,
        half_height: float,
        text: str,
        *,
        fill=PALETTE["decision"],
        outline=PALETTE["decision_outline"],
        text_size: int = 24,
        width: int = 3,
    ) -> None:
        points = [
            (cx, cy - half_height),
            (cx + half_width, cy),
            (cx, cy + half_height),
            (cx - half_width, cy),
        ]
        self.draw.polygon(points, fill=fill)
        self.draw.line(points + [points[0]], fill=outline, width=width)
        self.text(cx, cy, text, size=text_size)

    def line(
        self,
        points: Iterable[Sequence[float]],
        *,
        color=PALETTE["line"],
        width: int = 4,
    ) -> None:
        self.draw.line([tuple(p) for p in points], fill=color, width=width, joint="curve")

    def arrow(
        self,
        points: Iterable[Sequence[float]],
        *,
        label: str | None = None,
        color=PALETTE["line"],
        width: int = 4,
        bidirectional: bool = False,
        head_size: int = 16,
        label_size: int = 20,
        label_pos: Sequence[float] | None = None,
        label_bg=(255, 255, 255),
        text_color=None,
    ) -> None:
        pts = [tuple(p) for p in points]
        self.draw.line(pts, fill=color, width=width, joint="curve")
        self._arrow_head(pts[-2], pts[-1], color, head_size)
        if bidirectional:
            self._arrow_head(pts[1], pts[0], color, head_size)
        if label:
            if label_pos is None:
                (x1, y1), (x2, y2) = pts[-2], pts[-1]
                label_pos = ((x1 + x2) / 2, (y1 + y2) / 2)
            self._label(
                label_pos[0],
                label_pos[1],
                label,
                size=label_size,
                background=label_bg,
                text_color=text_color,
            )

    # ----------------------------------------------------------------- internals
    def _arrow_head(self, start, end, color, size: int) -> None:
        x1, y1 = start
        x2, y2 = end
        dx, dy = x2 - x1, y2 - y1
        length = max((dx * dx + dy * dy) ** 0.5, 1.0)
        ux, uy = dx / length, dy / length
        px, py = -uy, ux
        p1 = (x2 - ux * size + px * size * 0.55, y2 - uy * size + py * size * 0.55)
        p2 = (x2 - ux * size - px * size * 0.55, y2 - uy * size - py * size * 0.55)
        self.draw.polygon([(x2, y2), p1, p2], fill=color)

    def _label(
        self,
        cx: float,
        cy: float,
        text: str,
        *,
        size: int,
        background,
        text_color=None,
    ) -> None:
        font = self.font(size)
        bbox = self.draw.multiline_textbbox(
            (0, 0), str(text), font=font, anchor="mm", spacing=4, align="center"
        )
        pad = 6
        self.draw.rectangle(
            (
                cx + bbox[0] - pad,
                cy + bbox[1] - pad,
                cx + bbox[2] + pad,
                cy + bbox[3] + pad,
            ),
            fill=background,
        )
        self.text(cx, cy, str(text), size=size, fill=text_color or PALETTE["text"], spacing=4)

    # ---------------------------------------------------------------------- output
    def save(self, path: str | Path) -> Path:
        out = Path(path)
        out.parent.mkdir(parents=True, exist_ok=True)
        self.image.save(out)
        return out
