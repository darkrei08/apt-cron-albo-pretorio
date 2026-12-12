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
class TwoColumnReadingOrderTest(unittest.TestCase):
    """OCR-02: columns sharing baselines must not interleave line by line."""

    def assert_column_order(self, md):
        left = [md.index(s) for s in (
            "Alpha riga uno", "Alpha riga due", "Alpha riga tre")]
        right = [md.index(s) for s in (
            "Beta riga uno", "Beta riga due", "Beta riga tre")]
        self.assertEqual(left, sorted(left))
        self.assertLess(max(left), min(right), md)

    def test_born_digital_two_column(self):
        with tempfile.TemporaryDirectory() as directory:
            out = Path(directory) / "out.md"
            convert.pdf_to_markdown(ROOT / "fixtures" / "two-column-born-digital.pdf", out)
            self.assert_column_order(out.read_text(encoding="utf-8"))

    @unittest.skipUnless(shutil.which("tesseract"), "tesseract required")
    def test_scanned_two_column_without_docling(self):
        # The archive image ships no Docling: the Tesseract fallback path
        # is the production OCR path and must order columns itself.
        with tempfile.TemporaryDirectory() as directory:
            out = Path(directory) / "out.md"
            with mock.patch.object(convert, "_docling_markdown", return_value=None):
                convert.pdf_to_markdown(ROOT / "fixtures" / "two-column-scanned.pdf", out)
            self.assert_column_order(out.read_text(encoding="utf-8"))

    def test_single_column_table_still_a_table(self):
        src = ROOT / "fixtures" / "born-digital.pdf"
        if not src.exists():
            self.skipTest("born-digital fixture missing")
        with tempfile.TemporaryDirectory() as directory:
            out = Path(directory) / "out.md"
            convert.pdf_to_markdown(src, out)
            md = out.read_text(encoding="utf-8")
            self.assertIn("| Alpha | 100 |", md)
            self.assertIn("| Beta | 250 |", md)

    def test_fingerprint_changes_with_config(self):
        fp = convert.conversion_fingerprint("a" * 64)
        self.assertEqual(fp, convert.conversion_fingerprint("a" * 64))
        self.assertNotEqual(fp, convert.conversion_fingerprint("b" * 64))

    def test_fingerprint_captures_environment_and_config(self):
        comp = convert._fingerprint_components("a" * 64)
        for key in ("pymupdf", "tesseract", "tessdata", "ocr_lang", "ocr_dpi",
                    "ocr_psm", "ocr_preprocess", "docling", "docling_models",
                    "converter", "schema", "source_sha256"):
            self.assertIn(key, comp)
        self.assertEqual(set(comp["tessdata"]), {"ita", "eng"})
        fp_psm3 = convert.conversion_fingerprint("a" * 64)
        with mock.patch.object(convert, "OCR_PSM", "6"):
            self.assertNotEqual(fp_psm3, convert.conversion_fingerprint("a" * 64))

    @unittest.skipUnless(shutil.which("tesseract"), "tesseract required")
    def test_unequal_columns_scanned(self):
        with tempfile.TemporaryDirectory() as directory:
            out = Path(directory) / "out.md"
            with mock.patch.object(convert, "_docling_markdown", return_value=None):
                convert.pdf_to_markdown(ROOT / "fixtures" / "two-column-unequal-scanned.pdf", out)
            md = out.read_text(encoding="utf-8")
        self.assertLess(md.index("Capitolo U00060"), md.index("La colonna destra"))
        self.assertIn("5.000,00", md)
        self.assertIn("PAP=00245-2026", md)

    def test_three_columns_born_digital(self):
        with tempfile.TemporaryDirectory() as directory:
            out = Path(directory) / "out.md"
            convert.pdf_to_markdown(ROOT / "fixtures" / "three-column-born-digital.pdf", out)
            md = out.read_text(encoding="utf-8")
        self.assertLess(md.index("Uno terza"), md.index("Due prima"))
        self.assertLess(md.index("Due terza"), md.index("Tre prima"))

    def test_mixed_pages_and_mid_heading(self):
        with tempfile.TemporaryDirectory() as directory:
            out = Path(directory) / "out.md"
            convert.pdf_to_markdown(ROOT / "fixtures" / "mixed-pages-born-digital.pdf", out)
            md = out.read_text(encoding="utf-8")
        page2 = md.split("## Pagina 2")[1]
        self.assertLess(page2.index("Alpha riga due"), page2.index("Beta riga uno"))
        self.assertLess(page2.index("Beta riga due"), page2.index("Titolo intermedio"))
        self.assertLess(page2.index("Titolo intermedio"), page2.index("Alpha riga tre"))

    @unittest.skipUnless(shutil.which("tesseract"), "tesseract required")
    def test_watermark_only_text_layer_still_ocrs(self):
        with tempfile.TemporaryDirectory() as directory:
            out = Path(directory) / "out.md"
            with mock.patch.object(convert, "_docling_markdown", return_value=None):
                convert.pdf_to_markdown(ROOT / "fixtures" / "watermark-scanned.pdf", out)
            md = out.read_text(encoding="utf-8")
        self.assertIn("Relazione di prova", md)

    def test_split_docling_pages_requires_exact_positional_split(self):
        self.assertEqual(convert._split_docling_pages("whole text", 3), [])
        self.assertEqual(convert._split_docling_pages("a\x0cb", 3), [])
        self.assertEqual(convert._split_docling_pages("a\x0c\x0cc", 3),
                         ["a\n", "", "c\n"])
        self.assertEqual(convert._split_docling_pages("only", 1), ["only\n"])

    @unittest.skipUnless(HAS_FITZ, "PyMuPDF required")
    @unittest.skipUnless(shutil.which("tesseract"), "tesseract required")
    def test_docling_without_page_breaks_falls_back_per_page(self):
        # Regression: unattributed whole-document Docling text was assigned
        # to the first OCR page (and duplicated native content). It must
        # never appear in the output; OCR pages fall back per page.
        fitz = __import__("fitz")
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "mixed.pdf"
            doc = fitz.open()
            page1 = doc.new_page()
            page1.insert_text((72, 72), "Testo nativo pagina uno")
            page2 = doc.new_page()
            shape = page2.new_shape()
            shape.draw_rect(fitz.Rect(100, 100, 220, 160))
            shape.finish(fill=(0.2, 0.2, 0.8)); shape.commit()
            doc.save(source); doc.close()
            out = Path(directory) / "out.md"
            with mock.patch.object(convert, "_docling_markdown", return_value="ZZZWHOLEDOCTEXT"):
                info = convert.pdf_to_markdown(source, out)
            md = out.read_text(encoding="utf-8")
        self.assertNotIn("ZZZWHOLEDOCTEXT", md)
        self.assertEqual(info["engine"], "pymupdf+tesseract")
        self.assertIn("Testo nativo pagina uno", md)
        self.assertEqual(md.count("Testo nativo pagina uno"), 1)

    @unittest.skipUnless(shutil.which("tesseract"), "tesseract required")
    def test_rotated_scan_emits_layout_warning(self):
        with tempfile.TemporaryDirectory() as directory:
            out = Path(directory) / "out.md"
            with mock.patch.object(convert, "_docling_markdown", return_value=None):
                info = convert.pdf_to_markdown(ROOT / "fixtures" / "rotated-scanned.pdf", out)
            md = out.read_text(encoding="utf-8")
        self.assertTrue(info["layout_warnings"], md)
        self.assertIn("layout_warnings", md)

    @unittest.skipUnless(HAS_FITZ, "PyMuPDF required")
    def test_prose_heavy_borderless_table_stays_table(self):
        fitz = __import__("fitz")
        with tempfile.TemporaryDirectory() as directory:
            src = Path(directory) / "table.pdf"
            doc = fitz.open(); page = doc.new_page(width=595, height=842)
            rows = [
                ("Impegno di spesa per la missione istituzionale del personale dipendente", "5.000,00"),
                ("Impegno di spesa per il Direttore Generale dell'agenzia regionale", "3.000,00"),
                ("Impegno di spesa per il collegio dei revisori dei conti esterni", "30.000,00"),
            ]
            y = 100
            for left, right in rows:
                page.insert_text((40, y), left, fontsize=9, fontname="helv")
                page.insert_text((430, y), right, fontsize=9, fontname="helv")
                y += 24
            doc.save(src); doc.close()
            out = Path(directory) / "out.md"
            convert.pdf_to_markdown(src, out)
            md = out.read_text(encoding="utf-8")
        self.assertIn("| Impegno di spesa per la missione istituzionale del personale dipendente | 5.000,00 |", md)
        self.assertIn("| 30.000,00 |", md)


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
