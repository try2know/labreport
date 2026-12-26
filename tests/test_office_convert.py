"""Tests for legacy Office conversion, format sniffing and non-blocking warnings."""
from __future__ import annotations

import importlib.util
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from labreport import office_convert
from labreport.draft import source_warnings, unresolved_source_issues
from labreport.ingest import ingest_workspace
from labreport.json_io import read_json

OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"


def _fake_ole_doc(path: Path) -> None:
    payload = OLE_MAGIC + b"\x00" * 64 + "WordDocument".encode("utf-16le") + b"\x00" * 512
    path.write_bytes(payload)


class OfficeConvertTests(unittest.TestCase):
    def test_detect_format_by_magic_not_extension(self) -> None:
        with tempfile.TemporaryDirectory(prefix="lr_fmt_") as td:
            root = Path(td)
            zip_docx = root / "renamed.doc"
            with zipfile.ZipFile(zip_docx, "w") as zf:
                zf.writestr("word/document.xml", "<w:document/>")
            self.assertEqual(office_convert.detect_office_format(zip_docx), "docx")

            zip_pptx = root / "renamed.ppt"
            with zipfile.ZipFile(zip_pptx, "w") as zf:
                zf.writestr("ppt/presentation.xml", "<p:presentation/>")
            self.assertEqual(office_convert.detect_office_format(zip_pptx), "pptx")

            doc = root / "legacy.docx"
            _fake_ole_doc(doc)
            self.assertEqual(office_convert.detect_office_format(doc), "doc")

            ppt = root / "legacy.pptx"
            ppt.write_bytes(OLE_MAGIC + "PowerPoint Document".encode("utf-16le") + b"\x00" * 256)
            self.assertEqual(office_convert.detect_office_format(ppt), "ppt")

            pdf = root / "a.pdf"
            pdf.write_bytes(b"%PDF-1.7\n")
            self.assertEqual(office_convert.detect_office_format(pdf), "pdf")

    def test_convert_legacy_falls_back_to_next_backend_and_caches(self) -> None:
        with tempfile.TemporaryDirectory(prefix="lr_conv_") as td:
            root = Path(td)
            src = root / "指导书.doc"
            _fake_ole_doc(src)
            work = root / "work"
            backends = [
                {"id": "fake-fail", "label": "Fake Fail", "engine": "word", "progid": "Fake.Fail"},
                {"id": "fake-ok", "label": "Fake OK", "engine": "word", "progid": "Fake.OK"},
            ]
            calls: list[str] = []

            def fake_run(backend, source, dst, timeout):
                calls.append(backend["id"])
                if backend["id"] == "fake-fail":
                    raise RuntimeError("模拟失败")
                dst.write_bytes(b"converted-docx-bytes")

            with patch.object(office_convert, "_backends_for", return_value=backends), patch.object(
                office_convert, "_com_registered", return_value=True
            ), patch.object(office_convert, "_run_com_backend", side_effect=fake_run):
                first = office_convert.convert_legacy(src, "docx", work)
                self.assertTrue(first["ok"])
                self.assertEqual(first["backend"], "fake-ok")
                self.assertFalse(first["cached"])
                self.assertEqual(calls, ["fake-fail", "fake-ok"])
                self.assertTrue(Path(first["path"]).is_file())
                self.assertEqual(Path(first["path"]).read_bytes(), b"converted-docx-bytes")

                second = office_convert.convert_legacy(src, "docx", work)
                self.assertTrue(second["ok"])
                self.assertTrue(second["cached"])
                self.assertEqual(calls, ["fake-fail", "fake-ok"])  # cache hit, no new conversion

            # Source file must never be modified.
            self.assertTrue(src.read_bytes().startswith(OLE_MAGIC))

    def test_ingest_warns_and_continues_when_conversion_unavailable(self) -> None:
        with tempfile.TemporaryDirectory(prefix="lr_legacy_") as td:
            root = Path(td)
            mat = root / "materials"
            mat.mkdir()
            _fake_ole_doc(mat / "实验指导书.doc")
            work = root / "work"
            with patch.object(office_convert, "_com_registered", return_value=False), patch.object(
                office_convert, "find_soffice", return_value=None
            ):
                summary = ingest_workspace(mat, work, enable_ocr=False)
            self.assertEqual(summary["blocks"], 0)
            self.assertEqual(summary["warnings"], 1)
            manifest = read_json(work / "manifest.json")
            self.assertEqual(len(manifest["warnings"]), 1)
            warning = manifest["warnings"][0]
            self.assertEqual(warning["type"], "conversion_failed")
            self.assertIn("空白", warning["message"])
            self.assertIn(".docx", warning["message"])
            entry = manifest["files"][0]
            self.assertFalse(entry["conversion"]["ok"])
            self.assertEqual(entry["block_count"], 0)
            # Conversion failure is a warning, not a blocking source issue.
            self.assertEqual(unresolved_source_issues(work), [])
            self.assertEqual(len(source_warnings(work)), 1)
            brief = read_json(work / "brief.json")
            self.assertTrue(any("空白" in w["message"] for w in brief["source_warnings"]))

    def test_renamed_docx_is_parsed_without_conversion(self) -> None:
        if importlib.util.find_spec("docx") is None:
            self.skipTest("需要 python-docx")
        from docx import Document

        with tempfile.TemporaryDirectory(prefix="lr_rename_") as td:
            root = Path(td)
            mat = root / "materials"
            mat.mkdir()
            doc = Document()
            doc.add_paragraph("实验目的：掌握双绞线制作。")
            doc.save(mat / "指导书.doc")  # actually a ZIP/.docx renamed to .doc
            work = root / "work"
            summary = ingest_workspace(mat, work, enable_ocr=False)
            self.assertEqual(summary["blocks"], 1)
            self.assertEqual(summary["warnings"], 0)
            manifest = read_json(work / "manifest.json")
            entry = manifest["files"][0]
            self.assertNotIn("conversion", entry)
            self.assertIn("实际为 .docx 格式", entry["note"] or "")

    def test_doctor_report_shape(self) -> None:
        report = office_convert.doctor_report(probe=False)
        self.assertIn("converters", report)
        self.assertIn("docx", report["converters"])
        self.assertIn("pptx", report["converters"])
        docx_ids = [item["id"] for item in report["converters"]["docx"]]
        pptx_ids = [item["id"] for item in report["converters"]["pptx"]]
        self.assertEqual(docx_ids, ["msword", "wps-writer", "libreoffice"])
        self.assertEqual(pptx_ids, ["mspowerpoint", "wps-presentation", "libreoffice"])
        for items in report["converters"].values():
            self.assertTrue(all("available" in item and "detail" in item for item in items))


if __name__ == "__main__":
    unittest.main()
