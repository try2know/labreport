"""Optional tests for the Pillow-based diagram helpers."""
from __future__ import annotations

import shutil
import unittest
import uuid
from contextlib import contextmanager
from pathlib import Path

from PIL import Image

from labreport.diagrams import Canvas, find_cjk_font


@contextmanager
def temp_workspace():
    path = Path.cwd() / f".labreport-test-{uuid.uuid4().hex}"
    path.mkdir()
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)


class DiagramTests(unittest.TestCase):
    def test_canvas_saves_image(self) -> None:
        try:
            font = find_cjk_font()
        except FileNotFoundError:
            self.skipTest("当前系统没有可用的中文字体")
        with temp_workspace() as tmp:
            out = Path(tmp) / "diagram.png"
            canvas = Canvas(640, 360, font_path=font)
            canvas.box(40, 40, 240, 90, "开始", fill=(227, 240, 255))
            canvas.diamond(420, 180, 120, 55, "成功？")
            canvas.arrow([(160, 130), (160, 180), (300, 180)], label="测试")
            canvas.save(out)
            self.assertTrue(out.is_file())
            with Image.open(out) as image:
                self.assertEqual(image.size, (640, 360))


if __name__ == "__main__":
    unittest.main()
