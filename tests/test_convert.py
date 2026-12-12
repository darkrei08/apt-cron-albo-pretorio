import importlib.util
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("convert", ROOT / "tools" / "convert.py")
convert = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(convert)

HAS_PDF_ENGINE = bool(shutil.which("pandoc") and (shutil.which("weasyprint") or shutil.which("pdflatex") or shutil.which("xelatex")))
HAS_FITZ = importlib.util.find_spec("fitz") is not None


def write_pdf(path):
    fitz = __import__("fitz")
    doc = fitz.open()
    page = doc.new_page()
    page.insert_text((72, 72), "Allegato di prova con testo sufficiente qui")
    doc.save(path)
    doc.close()


@unittest.skipUnless(HAS_PDF_ENGINE, "pandoc + pdf engine required")
class ConvertTreeTest(unittest.TestCase):
    def make_layout(self, directory):
        base = Path(directory)
        (base / "input").mkdir()
        (base / "README.md").write_text("# Atto di prova\n\nTesto del README radice.\n", encoding="utf-8")
        (base / "input" / ".gitkeep").write_text("", encoding="utf-8")
        return base

    def test_root_readme_included_by_default(self):
        with tempfile.TemporaryDirectory() as directory:
            base = self.make_layout(directory)
            stats = convert.convert_tree(base / "input", base / "output", "md2pdf")
            self.assertEqual(stats["errors"], [], stats["errors"])
            self.assertEqual(stats["md2pdf"], 1)
            pdf = base / "output" / "pdf" / "README.pdf"
            self.assertTrue(pdf.exists())
            self.assertEqual(pdf.read_bytes()[:4], b"%PDF")
            self.assertTrue((base / "output" / "pdf" / "README.pdf.sha256").exists())

    def test_hash_skip_and_stale_mtime_reconvert(self):
        with tempfile.TemporaryDirectory() as directory:
            base = self.make_layout(directory)
            convert.convert_tree(base / "input", base / "output", "md2pdf")
            second = convert.convert_tree(base / "input", base / "output", "md2pdf")
            self.assertEqual(second["md2pdf"], 0)
            self.assertEqual(second["skipped"], 1)
            # Content changed but mtime set older than target: hash must win.
            target = base / "output" / "pdf" / "README.pdf"
            (base / "README.md").write_text("# Atto cambiato\n\nNuovo testo.\n", encoding="utf-8")
            import os, time
            old = target.stat().st_mtime + 100
            os.utime(base / "README.md", (old - 10, old - 10))
            third = convert.convert_tree(base / "input", base / "output", "md2pdf")
            self.assertEqual(third["md2pdf"], 1)

    def test_missing_sidecar_reconverts(self):
        with tempfile.TemporaryDirectory() as directory:
            base = self.make_layout(directory)
            convert.convert_tree(base / "input", base / "output", "md2pdf")
            (base / "output" / "pdf" / "README.pdf.sha256").unlink()
            again = convert.convert_tree(base / "input", base / "output", "md2pdf")
            self.assertEqual(again["md2pdf"], 1)

    def test_fixtures_not_pulled_in(self):
        with tempfile.TemporaryDirectory() as directory:
            base = self.make_layout(directory)
            (base / "fixtures").mkdir()
            (base / "fixtures" / "sample.md").write_text("# Fixture\n", encoding="utf-8")
            convert.convert_tree(base / "input", base / "output", "md2pdf")
            self.assertFalse((base / "output" / "pdf" / "sample.pdf").exists())
            # But explicit --input fixtures converts it.
            stats = convert.convert_tree(base / "fixtures", base / "out2", "md2pdf")
            self.assertEqual(stats["md2pdf"], 1)
            self.assertTrue((base / "out2" / "pdf" / "sample.pdf").exists())

    def test_resource_path_passed_for_images(self):
        with tempfile.TemporaryDirectory() as directory:
            base = self.make_layout(directory)
            src = base / "README.md"
            with mock.patch.object(convert.subprocess, "run") as run:
                run.return_value.returncode = 0
                run.return_value.stderr = ""
                def fake_run(cmd, **kw):
                    out = Path(cmd[cmd.index("-o") + 1])
                    out.parent.mkdir(parents=True, exist_ok=True)
                    out.write_bytes(b"%PDF-fake")
                    return run.return_value
                run.side_effect = fake_run
                convert.md_to_pdf(src, base / "out.pdf", convert._resource_paths(base / "input", src))
                cmd = run.call_args[0][0]
                self.assertTrue(any(a.startswith("--resource-path=") for a in cmd), cmd)


@unittest.skipUnless(HAS_FITZ, "PyMuPDF required")
class Pdf2MdTest(unittest.TestCase):
    def test_attachment_pdf_under_input_becomes_markdown(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            (base / "input" / "atto1").mkdir(parents=True)
            write_pdf(base / "input" / "atto1" / "allegato.pdf")
            stats = convert.convert_tree(base / "input", base / "output", "pdf2md")
            self.assertEqual(stats["errors"], [], stats["errors"])
            self.assertEqual(stats["pdf2md"], 1)
            md = (base / "output" / "markdown" / "atto1" / "allegato.md").read_text(encoding="utf-8")
            self.assertIn("source_file: allegato.pdf", md)
            self.assertIn("## Pagina 1", md)
            self.assertTrue((base / "output" / "markdown" / "atto1" / "allegato.md.sha256").exists())


if __name__ == "__main__":
    unittest.main()
