"""Regenerate the repository's generic cover template.

Usage:
    python scripts/make_template.py
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from labreport.cover import create_cover_docx  # noqa: E402


if __name__ == "__main__":
    target = create_cover_docx(ROOT / "templates" / "cover.docx")
    print(f"已生成：{target}")
