import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import apt_cron
import private_archive
import sys

HAS_FITZ = __import__("importlib.util").util.find_spec("fitz") is not None


def completed(command, code=0, stdout=b"", stderr=b""):
    return subprocess.CompletedProcess(command, code, stdout=stdout, stderr=stderr)


class PrivateArchiveTest(unittest.TestCase):
    DESTINATIONS = [
        {"name": "dropbox", "remote": "dropbox_archive", "root": "APT-Basilicata"},
        {"name": "drive", "remote": "drive_archive", "root": "APT-Basilicata"},
    ]

    def make_archive(self, directory, fake):
        return private_archive.PrivateArchive(
            registry_path=Path(directory) / "registry.json",
            lock_path=Path(directory) / "registry.lock",
            destinations=self.DESTINATIONS,
            runner=fake,
        )

    def documents(self):
        return [
            {
                "source_url": "https://example.test/atto.pdf",
                "filename": "atto.pdf",
                "content": b"atto",
            },
            {
                "source_url": "https://example.test/allegato.pdf",
                "filename": "allegato.pdf",
                "content": b"allegato",
            },
        ]

    def package_target(self, archive, destination, manifest, relative):
        return archive.target_for(
            destination, f"{manifest['package_path']}/{relative}"
        )

    def test_stage_verifies_both_destinations_and_writes_one_marker_each(self):
        fake = FakeRclone()
        with tempfile.TemporaryDirectory() as directory:
            archive = self.make_archive(directory, fake)
            result = archive.stage_notice(notice(), "notice-fingerprint", self.documents())
            registry = json.loads((Path(directory) / "registry.json").read_text())

        self.assertTrue(result["ok"])
        self.assertEqual(
            {item["status"] for item in result["destinations"].values()}, {"verified"}
        )
        entry = registry["notices"]["791962"]
        self.assertEqual(
            {item["status"] for item in entry["destinations"].values()}, {"verified"}
        )
        markers = [t for t in fake.rcat_targets() if t.endswith(".archive-complete.json")]
        # Two documents plus README, marker, index and manifest per destination.
        self.assertTrue(all("/_tecnico/" in t for t in markers))
        self.assertEqual(len(fake.rcat_targets()), 14)  # +README.md +README.pdf per destination
        self.assertEqual(len(markers), 2)
        for name in ("dropbox", "drive"):
            self.assertTrue(any(name in marker for marker in markers))

    def test_digest_path_is_stable_and_derived_from_content(self):
        first = private_archive.build_manifest(notice(), "fp", self.documents())
        second = private_archive.build_manifest(notice(), "fp", self.documents())
        changed = private_archive.build_manifest(
            notice(),
            "fp",
            [self.documents()[0], dict(self.documents()[1], content=b"diverso")],
        )

        self.assertEqual(first["manifest_digest"], second["manifest_digest"])
        self.assertNotEqual(first["manifest_digest"], changed["manifest_digest"])
        self.assertEqual(first["package_path"], "Albo_Pretorio/2026/2026-11-25_244__Atto_di_prova")  # title excerpt; no responsible in fixture
        self.assertEqual(
            [file["path"] for file in first["files"]],
            ["atto.pdf", "allegato.pdf", "README.pdf"],  # + converted sheet, in-memory
        )
        self.assertEqual(first["files"][0]["path"], "atto.pdf")
        self.assertEqual(first["act_date"], "2026-11-25")
        self.assertEqual(first["notice_id"], "791962")

    def test_conflicting_existing_object_is_not_overwritten(self):
        fake = FakeRclone()
        with tempfile.TemporaryDirectory() as directory:
            archive = self.make_archive(directory, fake)
            manifest = private_archive.build_manifest(notice(), "fp", self.documents())
            target = self.package_target(
                archive, self.DESTINATIONS[0], manifest, manifest["files"][0]["path"]
            )
            fake.objects[target] = b"contenuto diverso e piu lungo"

            result = archive.stage_notice(notice(), "notice-fingerprint", self.documents())
            registry = json.loads((Path(directory) / "registry.json").read_text())

        self.assertFalse(result["ok"])
        self.assertEqual(result["destinations"]["dropbox"]["status"], "conflict")
        self.assertEqual(
            registry["notices"]["791962"]["destinations"]["dropbox"]["status"], "conflict"
        )
        self.assertNotIn(target, fake.rcat_targets())
        # The unaffected destination still completes.
        self.assertEqual(result["destinations"]["drive"]["status"], "verified")

    def test_same_size_unknown_object_is_conflict_not_overwritten(self):
        # ADR 0018 pre-write check: an existing same-size object with different
        # bytes that this notice never verified must abort as conflict, even
        # when it differs only in content (no size mismatch to catch it).
        fake = FakeRclone()
        with tempfile.TemporaryDirectory() as directory:
            archive = self.make_archive(directory, fake)
            manifest = private_archive.build_manifest(notice(), "fp", self.documents())
            target = self.package_target(
                archive, self.DESTINATIONS[0], manifest, manifest["files"][0]["path"]
            )
            fake.objects[target] = b"XXXX"  # same size as b"atto", never verified by us

            result = archive.stage_notice(notice(), "notice-fingerprint", self.documents())

        self.assertFalse(result["ok"])
        self.assertEqual(result["destinations"]["dropbox"]["status"], "conflict")
        self.assertNotIn(target, fake.rcat_targets())
        self.assertEqual(fake.objects[target], b"XXXX")

    def test_failed_upload_is_partial_and_retry_completes_without_reupload(self):
        fake = FakeRclone()
        with tempfile.TemporaryDirectory() as directory:
            archive = self.make_archive(directory, fake)
            manifest = private_archive.build_manifest(notice(), "fp", self.documents())
            failing = self.package_target(
                archive, self.DESTINATIONS[0], manifest, manifest["files"][0]["path"]
            )
            surviving = self.package_target(
                archive, self.DESTINATIONS[0], manifest, manifest["files"][1]["path"]
            )
            fake.fail_rcat.add(failing)

            first = archive.stage_notice(notice(), "notice-fingerprint", self.documents())
            uploaded_before = set(fake.objects)
            fake.commands.clear()

            second = archive.stage_notice(notice(), "notice-fingerprint", self.documents())

        self.assertFalse(first["ok"])
        self.assertEqual(first["destinations"]["dropbox"]["status"], "partial")
        self.assertTrue(second["ok"])
        self.assertEqual(second["destinations"]["dropbox"]["status"], "verified")
        # Only the missing file (plus meta files) is re-sent; the verified one is skipped.
        dropbox_uploads = [t for t in fake.rcat_targets() if t.startswith("dropbox_archive:")]
        self.assertEqual(len(dropbox_uploads), 5)  # missing file + README/meta, existing file skipped
        self.assertIn(surviving, uploaded_before)
        self.assertIn(surviving, fake.objects)

    def test_oversize_document_is_rejected_before_any_rclone_call(self):
        fake = FakeRclone()
        with tempfile.TemporaryDirectory() as directory:
            archive = self.make_archive(directory, fake)
            with self.assertRaises(ValueError):
                archive.stage_notice(
                    notice(),
                    "fp",
                    [
                        {
                            "source_url": "https://example.test/x",
                            "filename": "x",
                            "content": b"x" * (private_archive.DOCUMENT_MAX_BYTES + 1),
                        }
                    ],
                )
            leftovers = sorted(Path(directory).iterdir())

        self.assertEqual(fake.commands, [])
        self.assertEqual(leftovers, [])

    def test_second_process_fails_closed_while_the_lock_is_held(self):
        # Same-process nesting is reentrant by design (whole-run lock wraps
        # stage/refresh); a second PROCESS must still fail closed.
        import subprocess as _subprocess
        import sys as _sys
        with tempfile.TemporaryDirectory() as directory:
            lock = Path(directory) / "registry.json.lock"
            code = (
                "import private_archive\n"
                f"lock = r'{lock}'\n"
                "try:\n"
                "    with private_archive.single_writer(lock):\n"
                "        print('ACQUIRED')\n"
                "except RuntimeError:\n"
                "    print('BLOCKED')\n"
            )
            with private_archive.single_writer(lock):
                proc = _subprocess.run(
                    [_sys.executable, "-c", code], capture_output=True, text=True,
                    cwd=str(Path(private_archive.__file__).resolve().parent), timeout=60,
                )
        self.assertEqual(proc.stdout.strip(), "BLOCKED", proc.stderr)



    def test_native_hash_verification_avoids_full_cat_download(self):
        # ARC-PERF: Drive exposes SHA-256 and Dropbox its content-hash via
        # lsjson --hash; verification must use them instead of downloading
        # every uploaded PDF again with `rclone cat`. `cat` remains only for
        # the small _tecnico files and as fallback when no hash is exposed.
        fake = FakeRclone()
        with tempfile.TemporaryDirectory() as directory:
            archive = self.make_archive(directory, fake)
            result = archive.stage_notice(notice(), "notice-fingerprint", self.documents())
        self.assertTrue(result["ok"])
        cat_targets = [c[-1] for c, _ in fake.commands if c[1] == "cat"]
        pdf_cats = [t for t in cat_targets if t.endswith(".pdf")]
        self.assertEqual(pdf_cats, [])
        for record in result["destinations"].values():
            self.assertEqual(record.get("verify_method"), "native-hash")

    def test_same_size_changed_source_is_conflict_never_overwritten(self):
        # Immutable archive: a source object with different bytes at the same
        # path/size must conflict, never be overwritten. (Supersedes the old
        # act-799164 republication overwrite; revisions get their own paths.)
        fake = FakeRclone()
        with tempfile.TemporaryDirectory() as directory:
            archive = self.make_archive(directory, fake)
            first = archive.stage_notice(notice(), "fp1", self.documents())
            self.assertTrue(first["ok"])
            changed = self.documents()
            changed[0] = dict(changed[0], content=b"XXXX")  # same size (4), new bytes
            second = archive.stage_notice(notice(), "fp2", changed)
        self.assertFalse(second["ok"], second)
        for record in second["destinations"].values():
            self.assertEqual(record["status"], "conflict")
        drive_doc = [t for t in fake.objects if t.startswith("drive_archive:") and t.endswith("atto.pdf")][0]
        self.assertEqual(fake.objects[drive_doc], b"atto")  # original preserved

    def test_wrong_native_hash_is_rejected_not_marked_verified(self):
        fake = FakeRclone()
        fake.corrupt_hashes = True
        with tempfile.TemporaryDirectory() as directory:
            archive = self.make_archive(directory, fake)
            result = archive.stage_notice(notice(), "notice-fingerprint", self.documents())
        self.assertFalse(result["ok"])
        for record in result["destinations"].values():
            self.assertNotEqual(record["status"], "verified")

    def test_missing_native_hash_falls_back_to_cat_readback(self):
        fake = FakeRclone()
        fake.expose_hashes = False
        with tempfile.TemporaryDirectory() as directory:
            archive = self.make_archive(directory, fake)
            result = archive.stage_notice(notice(), "notice-fingerprint", self.documents())
        self.assertTrue(result["ok"])
        for record in result["destinations"].values():
            self.assertEqual(record.get("verify_method"), "cat-readback")
    def test_readme_summarizes_act_like_telegram_message(self):
        fake = FakeRclone()
        with tempfile.TemporaryDirectory() as directory:
            archive = self.make_archive(directory, fake)
            n = notice()
            n.update({
                "detail_url": "https://example.test/dettaglio/791962",
                "published": "2026-11-25",
                "expires": "2026-12-10",
                "status": "PUBBLICATO",
                "cntResponsabileProcedimento": "Mario Rossi",
            })
            result = archive.stage_notice(n, "fp", self.documents())
        self.assertTrue(result["ok"])
        readmes = [t for t in fake.objects if t.endswith("/README.md")]
        self.assertEqual(len(readmes), 2)
        for target in readmes:
            body = fake.objects[target].decode()
            self.assertIn("Atto di prova", body)
            self.assertIn("244/2026", body)
            self.assertIn("https://example.test/dettaglio/791962", body)
            self.assertIn("atto.pdf", body)
            self.assertIn("Pubblicato", body)

    def test_readme_matches_telegram_sections_and_formats_dates(self):
        fake = FakeRclone()
        with tempfile.TemporaryDirectory() as directory:
            archive = self.make_archive(directory, fake)
            n = notice()
            n.update({
                "detail_url": "https://example.test/dettaglio/791962",
                "published": "2026-11-25",
                "expires": "2026-12-10",
                "status": "PUBBLICATO",
                "category": "Determina Dirigenziale",
                "sector": "Amministrazione",
                "cntResponsabileProcedimento": "Mario Rossi",
                "cntDataDocumentoOrigine": "2026-11-20",
                "cntProponente": "Ufficio X",
            })
            result = archive.stage_notice(n, "fp", self.documents())
        self.assertTrue(result["ok"])
        body = next(v.decode() for k, v in fake.objects.items() if k.endswith("/README.md"))
        # Telegram order: Collegamenti, Titolo, Date e responsabile, Classificazione e stato, Dettagli.
        sections = ["Collegamenti", "Titolo", "Date e responsabile", "Classificazione e stato", "Dettagli"]
        positions = [body.index(s) for s in sections]
        self.assertEqual(positions, sorted(positions))
        self.assertIn("25/11/2026", body)
        self.assertIn("10/12/2026", body)
        self.assertIn("#Determina_Dirigenziale", body)
        self.assertIn("Mario Rossi", body)
        self.assertIn("Ufficio X", body)
        self.assertIn("## Documenti salvati", body)
        self.assertIn("atto.pdf", body)

    @unittest.skipUnless(HAS_FITZ, "PyMuPDF required")
    def test_stage_writes_readme_pdf_and_attachment_markdown(self):
        fitz = __import__("fitz")
        doc = fitz.open()
        page = doc.new_page()
        page.insert_text((72, 72), "Testo allegato atto di prova abbastanza lungo")
        real_pdf = doc.tobytes()
        doc.close()
        fake = FakeRclone()
        with tempfile.TemporaryDirectory() as directory:
            archive = self.make_archive(directory, fake)
            docs = [{"source_url": "https://example.test/allegato.pdf",
                     "filename": "allegato.pdf", "content": real_pdf}]
            result = archive.stage_notice(notice(), "fp", docs)
        self.assertTrue(result["ok"], result)
        readme_pdfs = [v for k, v in fake.objects.items() if k.endswith("/README.pdf")]
        self.assertEqual(len(readme_pdfs), 2)
        for body in readme_pdfs:
            self.assertEqual(body[:4], b"%PDF")
        mds = [v.decode() for k, v in fake.objects.items() if k.endswith("/allegato.md")]
        self.assertEqual(len(mds), 2)
        for body in mds:
            self.assertIn("source_file: allegato.pdf", body)
            self.assertIn("## Pagina 1", body)

    def _real_pdf(self):
        fitz = __import__("fitz")
        doc = fitz.open()
        page = doc.new_page()
        page.insert_text((72, 72), "Testo allegato atto di prova abbastanza lungo")
        body = doc.tobytes()
        doc.close()
        return body

    @unittest.skipUnless(HAS_FITZ, "PyMuPDF required")
    def test_source_readme_pdf_is_never_overwritten_by_conversion(self):
        real_pdf = self._real_pdf()
        manifest = private_archive.build_manifest(
            notice(), "fp",
            [{"source_url": "https://example.test/README.pdf",
              "filename": "README.pdf", "content": real_pdf}],
        )
        paths = [f["path"] for f in manifest["files"]]
        self.assertEqual(paths.count("README.pdf"), 1)
        self.assertEqual(manifest["contents"]["README.pdf"], real_pdf)
        self.assertTrue(any("collision" in n for n in manifest["conversion_notes"]))

    @unittest.skipUnless(HAS_FITZ, "PyMuPDF required")
    def test_source_markdown_is_never_overwritten_by_conversion(self):
        original = b"# Originale\n"
        manifest = private_archive.build_manifest(
            notice(), "fp",
            [{"source_url": "https://example.test/allegato.pdf",
              "filename": "allegato.pdf", "content": self._real_pdf()},
             {"source_url": "https://example.test/allegato.md",
              "filename": "allegato.md", "content": original}],
        )
        paths = [f["path"] for f in manifest["files"]]
        self.assertEqual(paths.count("allegato.md"), 1)
        self.assertEqual(manifest["contents"]["allegato.md"], original)
        self.assertTrue(any("collision" in n for n in manifest["conversion_notes"]))

    @unittest.skipUnless(HAS_FITZ, "PyMuPDF required")
    def test_readme_lists_converted_files(self):
        manifest = private_archive.build_manifest(
            notice(), "fp",
            [{"source_url": "https://example.test/allegato.pdf",
              "filename": "allegato.pdf", "content": self._real_pdf()}],
        )
        saved = manifest["readme"].split("## Documenti salvati", 1)[1]
        self.assertIn("README.pdf", saved)
        self.assertIn("allegato.md", saved)

    def test_source_readme_md_is_never_overwritten_by_sheet(self):
        original = b"# README sorgente\n"
        manifest = private_archive.build_manifest(
            notice(), "fp",
            [{"source_url": "https://example.test/README.md",
              "filename": "README.md", "content": original}],
        )
        paths = [f["path"] for f in manifest["files"]]
        self.assertEqual(paths.count("README.md"), 1)
        self.assertEqual(manifest["contents"]["README.md"], original)

    @unittest.skipUnless(HAS_FITZ, "PyMuPDF required")
    def test_case_insensitive_markdown_collision_is_skipped(self):
        original = b"# Originale\n"
        manifest = private_archive.build_manifest(
            notice(), "fp",
            [{"source_url": "https://example.test/Allegato.pdf",
              "filename": "Allegato.pdf", "content": self._real_pdf()},
             {"source_url": "https://example.test/allegato.md",
              "filename": "allegato.md", "content": original}],
        )
        md_paths = [f["path"] for f in manifest["files"] if f["path"].lower().endswith(".md")]
        self.assertEqual(len(md_paths), 1, md_paths)
        self.assertEqual(manifest["contents"][md_paths[0]], original)
        self.assertTrue(any("collision" in n for n in manifest["conversion_notes"]))

    def test_non_pdf_attachment_is_archived_without_markdown(self):
        manifest = private_archive.build_manifest(
            notice(), "fp",
            [{"source_url": "https://example.test/nota.txt", "filename": "nota.txt", "content": b"testo"}],
        )
        paths = [f["path"] for f in manifest["files"]]
        self.assertIn("nota.txt", paths)
        self.assertNotIn("nota.md", paths)

    def test_readme_without_expiry_says_scadenza_non_nota(self):
        body = private_archive.build_readme(notice(), {"act_number": "244", "act_year": "2026", "files": [], "package_path": "x"})
        self.assertIn("Scadenza: non nota", body)

    def test_act_without_documents_gets_readme_only_folder(self):
        fake = FakeRclone()
        with tempfile.TemporaryDirectory() as directory:
            archive = self.make_archive(directory, fake)
            result = archive.stage_notice(notice(), "fp", [])
        self.assertTrue(result["ok"], result)
        readmes = [t for t in fake.objects if t.endswith("/README.md")]
        self.assertEqual(len(readmes), 2)
        pdfs = [t for t in fake.objects if t.endswith(".pdf")]
        self.assertTrue(all(t.endswith("/README.pdf") for t in pdfs), pdfs)  # sheet PDF, no source docs
        for target in readmes:
            body = fake.objects[target].decode()
            # No source documents: the listing holds only the generated sheet PDF.
            self.assertIn("README.pdf", body)



class StubTransport:
    """Serves one source page, one attachment lookup and the raw document bytes."""

    def __init__(self, source, attachments, documents):
        self.source = source
        self.attachments = attachments
        self.documents = documents
        self.fetched = []

    def request(self, method, url, payload=None):
        if url.endswith("/files/791962"):
            return self.attachments
        return self.source

    def fetch_bytes(self, url):
        self.fetched.append(url)
        return self.documents[url]


class RunPrivateArchiveTest(unittest.TestCase):
    SOURCE = {
        "results": [
            {
                "id": 791962,
                "cntTitle": "Atto di prova",
                "cntAnnoNumeroPap": 2026,
                "cntNumeroPap": 244,
                "cntNaturaAttoLabel": "Determina",
                "cntDataInizioPubblicazione": "2026-11-25",
                "cntDataFinePubblicazione": "2026-12-10",
                "status": "PUBBLICATO",
            }
        ],
        "totalPages": 1,
    }
    ATTACHMENTS = {
        "error": False,
        "results": [
            {
                "documentoUnico": {
                    "mimeType": "application/pdf",
                    "downloadUrl": "https://example.test/atto.pdf",
                },
                "files": [
                    {
                        "mimeType": "application/pdf",
                        "downloadUrl": "https://example.test/allegato.pdf",
                    }
                ],
            }
        ],
    }
    DOCUMENTS = {
        "https://example.test/atto.pdf": b"atto",
        "https://example.test/allegato.pdf": b"allegato",
    }

    def config(self, directory):
        return {
            "source_url": "https://example.test/filter",
            "today": "2026-12-06",
            "nature_id": "200152",
            "size": 20,
            "detail_base": "https://example.test/dettaglio",
            "attachments_base": "https://example.test/api/pap/files",
            "index_dir": str(Path(directory) / "public"),
            "state_path": str(Path(directory) / "state.json"),
            "archive": True,
            "archive_registry_path": str(Path(directory) / "registry.json"),
            "archive_lock_path": "",
        }

    def test_dry_run_touches_no_remote_and_fetches_no_bytes(self):
        fake = FakeRclone()
        with tempfile.TemporaryDirectory() as directory:
            transport = StubTransport(self.SOURCE, self.ATTACHMENTS, self.DOCUMENTS)
            with mock.patch.object(private_archive.PrivateArchive, "_run", fake):
                result = apt_cron.run_private_archive(
                    transport, self.config(directory), dry_run=True
                )
            leftovers = sorted(path.name for path in Path(directory).iterdir())

        self.assertEqual(result["pending"], 1)
        self.assertEqual(result["staged"], 0)
        self.assertEqual(fake.commands, [])
        self.assertEqual(transport.fetched, [])
        self.assertEqual(leftovers, [])

    def test_live_run_copies_both_destinations_and_sends_no_telegram(self):
        fake = FakeRclone()
        with tempfile.TemporaryDirectory() as directory:
            with mock.patch.dict(
                os.environ,
                {
                    "APT_ARCHIVE_DROPBOX_REMOTE": "dropbox_archive",
                    "APT_ARCHIVE_DROPBOX_ROOT": "/Ced",
                    "APT_ARCHIVE_DRIVE_REMOTE": "drive_archive",
                    "APT_ARCHIVE_DRIVE_ROOT": "Ced",
                },
            ):
                transport = StubTransport(self.SOURCE, self.ATTACHMENTS, self.DOCUMENTS)
                with mock.patch.object(private_archive.PrivateArchive, "_run", fake):
                    first = apt_cron.run_private_archive(
                        transport, self.config(directory), dry_run=False
                    )
                    fake.commands.clear()
                    second = apt_cron.run_private_archive(
                        transport, self.config(directory), dry_run=False
                    )
            registry = json.loads((Path(directory) / "registry.json").read_text())
            state_exists = (Path(directory) / "state.json").exists()

        self.assertEqual(first["staged"], 1)
        self.assertNotIn("archive_errors", first)
        # A verified entry is not re-copied: no document bytes are fetched again.
        # Sheet/index maintenance may still read/write README and INDICE files.
        self.assertEqual(second["pending"], 0)
        self.assertEqual(second["staged"], 0)
        # No document bytes are fetched from the SOURCE again. Remote readback
        # of the already-verified PDFs (rclone cat) is allowed: refresh reads
        # them back to regenerate conversions. Source-PDF rcat uploads are
        # banned; regenerated README.pdf (our own output) may be rewritten.
        self.assertEqual(len(transport.fetched), 2)
        source_pdf_writes = [
            c for c in fake.commands
            if c[0][1] == "rcat" and c[0][-1].lower().endswith(".pdf")
            and not c[0][-1].lower().endswith("/readme.pdf")
        ]
        self.assertEqual(source_pdf_writes, [])
        self.assertEqual(
            registry["notices"]["791962"]["destinations"]["dropbox"]["status"], "verified"
        )
        self.assertEqual(
            registry["notices"]["791962"]["destinations"]["drive"]["status"], "verified"
        )
        # The private archive never writes Telegram publication state.
        self.assertFalse(state_exists)

    def test_archive_outcome_contract(self):
        cases = [
            ({"pending": 0, "staged": 0, "readme_refreshed": 0}, "NO_CHANGES"),
            ({"pending": 3, "staged": 3, "readme_refreshed": 0}, "SUCCESS"),
            ({"pending": 3, "staged": 1, "bounded_stop": True}, "PARTIAL"),
            ({"pending": 1, "staged": 0, "attachment_blocked": 1}, "PARTIAL"),
            ({"pending": 1, "staged": 0, "archive_errors": 2}, "FAILED"),
            ({"pending": 2, "staged": 1, "archive_errors": 1}, "PARTIAL"),
            ({"pending": 0, "staged": 1, "unresolved_revisions": 1}, "PARTIAL"),
        ]
        for result, expected in cases:
            self.assertEqual(apt_cron.archive_outcome(result), expected, result)

    def test_bounded_run_stops_after_max_actions(self):
        source = {
            "results": [
                {"id": 3, "cntTitle": "C", "cntAnnoNumeroPap": 2026, "cntNumeroPap": 3,
                 "cntDataInizioPubblicazione": "2026-12-10", "status": "PUBBLICATO"},
                {"id": 1, "cntTitle": "A", "cntAnnoNumeroPap": 2026, "cntNumeroPap": 1,
                 "cntDataInizioPubblicazione": "2026-11-01", "status": "PUBBLICATO"},
                {"id": 2, "cntTitle": "B", "cntAnnoNumeroPap": 2026, "cntNumeroPap": 2,
                 "cntDataInizioPubblicazione": "2026-11-20", "status": "PUBBLICATO"},
            ],
            "totalPages": 1,
        }
        fake = FakeRclone()
        with tempfile.TemporaryDirectory() as directory:
            transport = StubTransport(source, self.ATTACHMENTS, {})
            config = self.config(directory)
            config["archive_max_actions"] = 1
            with mock.patch.object(private_archive.PrivateArchive, "_run", fake):
                result = apt_cron.run_private_archive(transport, config, dry_run=False)
            self.assertEqual(result["staged"], 1)
            self.assertTrue(result["bounded_stop"])
            self.assertEqual(result["outcome"], "PARTIAL")

    def test_bounded_runtime_stops_before_actions(self):
        import itertools

        fake = FakeRclone()
        clock = itertools.count(0, 100)
        with tempfile.TemporaryDirectory() as directory:
            transport = StubTransport(self.SOURCE, self.ATTACHMENTS, self.DOCUMENTS)
            config = self.config(directory)
            config["archive_max_runtime_seconds"] = 50
            with mock.patch.object(private_archive.PrivateArchive, "_run", fake):
                with mock.patch.object(apt_cron.time, "monotonic", lambda: next(clock)):
                    result = apt_cron.run_private_archive(transport, config, dry_run=False)
            self.assertEqual(result["staged"], 0)
            self.assertTrue(result["bounded_stop"])
            self.assertEqual(result["outcome"], "PARTIAL")

    def test_archive_doctor_reports_checks_without_leaking_secrets(self):
        from types import SimpleNamespace

        def fake_runner(args, capture_output=True, text=True, timeout=30):
            if args[:2] == ["rclone", "version"]:
                return SimpleNamespace(returncode=0, stdout="rclone v1.70.0\n", stderr="")
            if args[:2] == ["rclone", "lsd"] and "dropbox_archive" in args[2]:
                return SimpleNamespace(returncode=1, stdout="", stderr="CRITICAL: failed token=SECRET123 boom")
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        with tempfile.TemporaryDirectory() as directory:
            reg = Path(directory) / "registry.json"
            reg.write_text(json.dumps({"notices": {"1": {}}}))
            config = {"archive_registry_path": str(reg), "source_url": "https://example.test/filter"}
            with mock.patch.dict(os.environ, {
                "APT_ARCHIVE_DROPBOX_REMOTE": "dropbox_archive",
                "APT_ARCHIVE_DROPBOX_ROOT": "/Ced",
                "APT_ARCHIVE_DRIVE_REMOTE": "drive_archive",
                "APT_ARCHIVE_DRIVE_ROOT": "Ced",
            }):
                with mock.patch("shutil.which", return_value="/usr/bin/tool"):
                    result = apt_cron.run_archive_doctor(config, runner=fake_runner)
        self.assertFalse(result["ok"])
        self.assertTrue(result["checks"]["rclone"]["ok"])
        self.assertTrue(result["checks"]["registry"]["ok"])
        self.assertTrue(result["checks"]["remote_drive"]["ok"])
        self.assertFalse(result["checks"]["remote_dropbox"]["ok"])
        self.assertNotIn("SECRET123", json.dumps(result))

    def test_attachment_error_blocks_notice_with_registry_marker_then_recovers(self):
        class FailingAttachments(StubTransport):
            def request(self, method, url, payload=None):
                if url.endswith("/files/791962"):
                    raise RuntimeError("boom allegati")
                return super().request(method, url, payload)

        fake = FakeRclone()
        with tempfile.TemporaryDirectory() as directory:
            with mock.patch.dict(
                os.environ,
                {
                    "APT_ARCHIVE_DROPBOX_REMOTE": "dropbox_archive",
                    "APT_ARCHIVE_DROPBOX_ROOT": "/Ced",
                    "APT_ARCHIVE_DRIVE_REMOTE": "drive_archive",
                    "APT_ARCHIVE_DRIVE_ROOT": "Ced",
                },
            ):
                failing = FailingAttachments(self.SOURCE, self.ATTACHMENTS, self.DOCUMENTS)
                with mock.patch.object(private_archive.PrivateArchive, "_run", fake):
                    blocked = apt_cron.run_private_archive(
                        failing, self.config(directory), dry_run=False
                    )
                    reg_path = Path(directory) / "registry.json"
                    entry = json.loads(reg_path.read_text())["notices"]["791962"]
                    self.assertEqual(blocked["attachment_blocked"], 1)
                    self.assertEqual(blocked["already_verified"], 0)
                    self.assertEqual(blocked["pending"], 0)
                    self.assertEqual(blocked["staged"], 0)
                    self.assertEqual(entry["destinations"], {})
                    self.assertIn("boom allegati", entry["attachment_error"]["error"])
                    transport = StubTransport(self.SOURCE, self.ATTACHMENTS, self.DOCUMENTS)
                    recovered = apt_cron.run_private_archive(
                        transport, self.config(directory), dry_run=False
                    )
                entry = json.loads(reg_path.read_text())["notices"]["791962"]
            self.assertEqual(recovered["staged"], 1)
            self.assertNotIn("attachment_error", entry)
            self.assertEqual(entry["destinations"]["dropbox"]["status"], "verified")

    def test_live_run_processes_oldest_first(self):
        source = {
            "results": [
                {"id": 3, "cntTitle": "C", "cntAnnoNumeroPap": 2026, "cntNumeroPap": 3,
                 "cntDataInizioPubblicazione": "2026-12-10", "status": "PUBBLICATO"},
                {"id": 1, "cntTitle": "A", "cntAnnoNumeroPap": 2026, "cntNumeroPap": 1,
                 "cntDataInizioPubblicazione": "2026-11-01", "status": "PUBBLICATO"},
                {"id": 2, "cntTitle": "B", "cntAnnoNumeroPap": 2026, "cntNumeroPap": 2,
                 "cntDataInizioPubblicazione": "2026-11-20", "status": "PUBBLICATO"},
            ],
            "totalPages": 1,
        }
        fake = FakeRclone()
        with tempfile.TemporaryDirectory() as directory:
            transport = StubTransport(source, self.ATTACHMENTS, {})
            # No documents: README-only path still stages and reports order via package_path.
            import contextlib, io
            stderr = io.StringIO()
            with mock.patch.object(private_archive.PrivateArchive, "_run", fake):
                with contextlib.redirect_stderr(stderr):
                    apt_cron.run_private_archive(transport, self.config(directory), dry_run=False)
        order = [m.group(1) for m in __import__("re").finditer(r"atto (\d+): senza documenti", stderr.getvalue())]
        self.assertEqual(order, ["1", "2", "3"])

    def test_live_run_refreshes_verified_readme_without_refetching_documents(self):
        # Second run after a README format change must re-stage the sheet
        # (README+meta only) instead of skipping as already verified.
        fake = FakeRclone()
        with tempfile.TemporaryDirectory() as directory:
            transport = StubTransport(self.SOURCE, self.ATTACHMENTS, self.DOCUMENTS)
            with mock.patch.object(private_archive.PrivateArchive, "_run", fake):
                first = apt_cron.run_private_archive(transport, self.config(directory), dry_run=False)
                self.assertEqual(first["staged"], 1)
                # Simulate a README format change: stale digest in the registry.
                reg_path = Path(directory) / "registry.json"
                reg = json.loads(reg_path.read_text())
                reg["notices"]["791962"]["readme_sha256"] = "stale"
                reg["digest"] = private_archive._registry_digest(reg)
                reg_path.write_text(json.dumps(reg))
                fetched_after_first = len(transport.fetched)
                second = apt_cron.run_private_archive(transport, self.config(directory), dry_run=False)
        self.assertEqual(second.get("readme_refreshed"), 1)
        self.assertEqual(len(transport.fetched), fetched_after_first)

    @unittest.skipUnless(HAS_FITZ, "PyMuPDF required")
    def test_second_run_without_changes_needs_no_refresh_or_reconversion(self):
        # OCR-05: unchanged sources + unchanged converter fingerprint must
        # not re-run conversion (or any remote write) on the next run.
        # Real PDF bytes required: fake non-PDF sources legitimately have
        # no <stem>.md conversion, which readme_stale treats as missing.
        fitz = __import__("fitz")
        def real_pdf(text):
            doc = fitz.open(); page = doc.new_page()
            page.insert_text((72, 72), text * 8)
            body = doc.tobytes(); doc.close()
            return body
        documents = {
            "https://example.test/atto.pdf": real_pdf("Testo atto di prova abbastanza lungo. "),
            "https://example.test/allegato.pdf": real_pdf("Testo allegato atto di prova. "),
        }
        fake = FakeRclone()
        with tempfile.TemporaryDirectory() as directory:
            transport = StubTransport(self.SOURCE, self.ATTACHMENTS, documents)
            with mock.patch.object(private_archive.PrivateArchive, "_run", fake):
                first = apt_cron.run_private_archive(transport, self.config(directory), dry_run=False)
                self.assertEqual(first["staged"], 1)
                reg = json.loads((Path(directory) / "registry.json").read_text())
                self.assertTrue(reg["notices"]["791962"].get("conversion_fingerprint"))
                fetched = len(transport.fetched)
                writes = len(fake.rcat_targets())
                second = apt_cron.run_private_archive(transport, self.config(directory), dry_run=False)
        self.assertEqual(second.get("readme_refreshed", 0), 0)
        self.assertEqual(second.get("staged", 0), 0)
        self.assertEqual(len(transport.fetched), fetched)
        self.assertEqual(len(fake.rcat_targets()), writes)

    @unittest.skipUnless(HAS_FITZ, "PyMuPDF required")
    def test_changed_source_pdf_same_url_detected_and_original_preserved(self):
        # T03: metadata fingerprint unchanged, bytes changed at same URL.
        # Revalidation must flag it and never overwrite the preserved original.
        fitz = __import__("fitz")
        def real_pdf(text):
            doc = fitz.open(); page = doc.new_page()
            page.insert_text((72, 72), text * 8)
            body = doc.tobytes(); doc.close()
            return body
        v1 = real_pdf("Testo allegato versione uno abbastanza lungo. ")
        documents = {
            "https://example.test/atto.pdf": real_pdf("Testo atto di prova abbastanza lungo. "),
            "https://example.test/allegato.pdf": v1,
        }
        fake = FakeRclone()
        with tempfile.TemporaryDirectory() as directory:
            config = self.config(directory); config["archive_revalidate_days"] = 0
            transport = StubTransport(self.SOURCE, self.ATTACHMENTS, documents)
            with mock.patch.object(private_archive.PrivateArchive, "_run", fake):
                first = apt_cron.run_private_archive(transport, config, dry_run=False)
                self.assertEqual(first["staged"], 1)
                remote_v1 = {k: v for k, v in fake.objects.items() if k.endswith("/allegato.pdf")}
                self.assertEqual(len(remote_v1), 2)
                v2 = real_pdf("Testo allegato versione due completamente diverso. ")
                transport.documents["https://example.test/allegato.pdf"] = v2
                second = apt_cron.run_private_archive(transport, config, dry_run=False)
                reg = json.loads((Path(directory) / "registry.json").read_text())
                entry = reg["notices"]["791962"]
                remote_now = {k: v for k, v in fake.objects.items() if k.endswith("/allegato.pdf")}
                # Idempotent: same detected change must not duplicate revision.
                apt_cron.run_private_archive(transport, config, dry_run=False)
                reg3 = json.loads((Path(directory) / "registry.json").read_text())
                revisions3 = reg3["notices"]["791962"].get("revisions", [])
        self.assertEqual(second.get("source_changed"), 1)
        self.assertEqual(second.get("staged", 0), 0)
        # Original preserved byte-for-byte at the original paths.
        originals_now = {k: v for k, v in remote_now.items() if "revision-" not in k}
        self.assertEqual(originals_now, remote_v1)
        # Revision stored separately, verified on both destinations, no alert.
        self.assertNotIn("source_revision_alert", entry)
        revisions = entry.get("revisions", [])
        self.assertEqual(len(revisions), 1)
        self.assertTrue(revisions[0]["package_path"].endswith("/revision-1"))
        self.assertTrue(all(r.get("status") == "verified" for r in revisions[0]["destinations"].values()))
        rev_objects = [v for k, v in remote_now.items() if "/revision-1/" in k]
        self.assertEqual(len(rev_objects), 2)
        self.assertTrue(all(v == v2 for v in rev_objects))
        self.assertEqual(len(revisions3), 1)

    @unittest.skipUnless(HAS_FITZ, "PyMuPDF required")
    def test_unchanged_source_revalidation_marks_checked_without_writes(self):
        fitz = __import__("fitz")
        def real_pdf(text):
            doc = fitz.open(); page = doc.new_page()
            page.insert_text((72, 72), text * 8)
            body = doc.tobytes(); doc.close()
            return body
        documents = {
            "https://example.test/atto.pdf": real_pdf("Testo atto di prova abbastanza lungo. "),
            "https://example.test/allegato.pdf": real_pdf("Testo allegato atto di prova. "),
        }
        fake = FakeRclone()
        with tempfile.TemporaryDirectory() as directory:
            config = self.config(directory); config["archive_revalidate_days"] = 0
            transport = StubTransport(self.SOURCE, self.ATTACHMENTS, documents)
            with mock.patch.object(private_archive.PrivateArchive, "_run", fake):
                apt_cron.run_private_archive(transport, config, dry_run=False)
                writes = len(fake.rcat_targets())
                second = apt_cron.run_private_archive(transport, config, dry_run=False)
                reg = json.loads((Path(directory) / "registry.json").read_text())
                entry = reg["notices"]["791962"]
        self.assertEqual(second.get("source_changed", 0), 0)
        self.assertEqual(second.get("readme_refreshed", 0), 0)
        self.assertTrue(entry.get("content_checked_at"))
        self.assertNotIn("source_revision_alert", entry)
        self.assertEqual(len(fake.rcat_targets()), writes)

    def test_archive_only_notice_selection_bounds_the_run(self):
        fake = FakeRclone()
        with tempfile.TemporaryDirectory() as directory:
            transport = StubTransport(self.SOURCE, self.ATTACHMENTS, self.DOCUMENTS)
            config = self.config(directory); config["archive_only_notice_ids"] = {"791962"}
            with mock.patch.object(private_archive.PrivateArchive, "_run", fake):
                result = apt_cron.run_private_archive(transport, config, dry_run=True)
            self.assertEqual(result["notices"], 1)
            config["archive_only_notice_ids"] = {"999999"}
            with mock.patch.object(private_archive.PrivateArchive, "_run", fake):
                with self.assertRaises(RuntimeError):
                    apt_cron.run_private_archive(transport, config, dry_run=True)

    @unittest.skipUnless(HAS_FITZ, "PyMuPDF required")
    def test_failed_conversion_is_not_cached_and_retries_next_run(self):
        # H2: a transient OCR failure must not be pinned by the fingerprint.
        fitz = __import__("fitz")
        def real_pdf(text):
            doc = fitz.open(); page = doc.new_page()
            page.insert_text((72, 72), text * 8)
            body = doc.tobytes(); doc.close()
            return body
        documents = {
            "https://example.test/atto.pdf": real_pdf("Testo atto di prova abbastanza lungo. "),
            "https://example.test/allegato.pdf": real_pdf("Testo allegato atto di prova. "),
        }
        fake = FakeRclone()
        convert_mod = private_archive._load_convert()
        with tempfile.TemporaryDirectory() as directory:
            transport = StubTransport(self.SOURCE, self.ATTACHMENTS, documents)
            with mock.patch.object(private_archive.PrivateArchive, "_run", fake):
                with mock.patch.object(convert_mod, "pdf_to_markdown", side_effect=RuntimeError("ocr boom")):
                    first = apt_cron.run_private_archive(transport, self.config(directory), dry_run=False)
                self.assertEqual(first["staged"], 1)
                reg = json.loads((Path(directory) / "registry.json").read_text())
                entry = reg["notices"]["791962"]
                self.assertIsNone(entry.get("conversion_fingerprint"))
                second = apt_cron.run_private_archive(transport, self.config(directory), dry_run=False)
                reg2 = json.loads((Path(directory) / "registry.json").read_text())
                names = {Path(f["path"]).name for f in reg2["notices"]["791962"]["files"]}
        self.assertEqual(second.get("readme_refreshed", 0), 1)
        self.assertIn("allegato.md", names)

    def test_stale_destination_digest_is_not_treated_as_verified(self):
        # Crash after stage_notice saved the new entry digest but before
        # transfer finished: destination records still attest the old digest.
        # The next run must not skip the act as already verified.
        fake = FakeRclone()
        with tempfile.TemporaryDirectory() as directory:
            transport = StubTransport(self.SOURCE, self.ATTACHMENTS, self.DOCUMENTS)
            with mock.patch.object(private_archive.PrivateArchive, "_run", fake):
                apt_cron.run_private_archive(transport, self.config(directory), dry_run=False)
                reg_path = Path(directory) / "registry.json"
                reg = json.loads(reg_path.read_text())
                entry = reg["notices"]["791962"]
                entry["manifest_digest"] = "0" * 64  # simulate post-crash save
                reg["digest"] = private_archive._registry_digest(reg)
                reg_path.write_text(json.dumps(reg))
                second = apt_cron.run_private_archive(transport, self.config(directory), dry_run=False)
                reg2 = json.loads(reg_path.read_text())
                entry2 = reg2["notices"]["791962"]
        self.assertGreaterEqual(second.get("staged", 0) + second.get("readme_refreshed", 0), 1)
        self.assertNotEqual(entry2.get("manifest_digest"), "0" * 64)
        self.assertTrue(all(v.get("status") == "verified" and v.get("manifest_digest") == entry2["manifest_digest"]
                            for v in entry2["destinations"].values()))

    def test_registry_save_interrupted_write_keeps_previous_file(self):
        with tempfile.TemporaryDirectory() as directory:
            reg_path = Path(directory) / "registry.json"
            archive = private_archive.PrivateArchive(reg_path, Path(directory) / "lock", [])
            archive.save_registry({"version": 1, "notices": {"1": {"v": 1}}})
            backup = reg_path.read_bytes()
            with mock.patch.object(private_archive.os, "replace", side_effect=OSError("crash")):
                with self.assertRaises(OSError):
                    archive.save_registry({"version": 1, "notices": {"1": {"v": 2}}})
            self.assertEqual(reg_path.read_bytes(), backup)
            self.assertEqual(archive.load_registry()["notices"]["1"]["v"], 1)
            leftovers = [p.name for p in Path(directory).iterdir() if p.name != "registry.json"]
            self.assertEqual(leftovers, [])

    def test_delivery_ledger_merges_registry_and_telegram_by_fingerprint(self):
        registry = {"notices": {
            "1": {"fingerprint": "fp1", "conversion_fingerprint": "cfp",
                  "destinations": {"drive": {"status": "verified", "manifest_digest": "d1", "last_attempt": "t", "last_error": None, "verify_method": "native-hash", "secret": "drop-me"}},
                  "revisions": [{"revision": 1, "destinations": {}}]},
            "2": {"fingerprint": "fp2", "destinations": {}},
            "3": {"fingerprint": "fp3", "destinations": {}},
        }}
        index = {"notices": {
            "1": [{"fingerprint": "fp1", "text_message_id": 10, "documents": [{"message_id": 11, "url": "https://secret.example/x"}]}],
            "2": [{"fingerprint": "stale-fp", "text_message_id": 20, "documents": []}],
            "4": [{"fingerprint": "fp4", "text_message_id": 40, "documents": []}],
        }}
        ledger = private_archive.build_delivery_ledger(registry, index)
        self.assertEqual(ledger["1"]["telegram"]["status"], "delivered")
        self.assertEqual(ledger["2"]["telegram"]["status"], "ambiguous")
        self.assertEqual(ledger["3"]["telegram"]["status"], "missing")
        self.assertEqual(ledger["4"]["telegram"]["status"], "ambiguous")
        # Sanitized: no url/secret keys survive.
        self.assertEqual(ledger["1"]["telegram"]["publications"][0]["documents"], [{"message_id": 11}])
        self.assertNotIn("secret", ledger["1"]["destinations"]["drive"])
        counts = private_archive.delivery_status_counts(ledger)
        self.assertEqual(counts["discovered"], 4)
        self.assertEqual(counts["telegram_delivered"], 1)
        self.assertEqual(counts["telegram_ambiguous"], 2)
        self.assertEqual(counts["telegram_missing"], 1)
        self.assertEqual(counts["destinations"]["drive"], {"verified": 1})
        self.assertEqual(counts["revision_detected"], 1)
        self.assertEqual(counts["conversion_cached"], 1)

    def test_single_writer_is_reentrant_in_one_process(self):
        import tempfile as _tf
        with _tf.TemporaryDirectory() as directory:
            lock = Path(directory) / "x.lock"
            with private_archive.single_writer(lock):
                with private_archive.single_writer(lock):
                    pass
            with private_archive.single_writer(lock):  # released cleanly
                pass

    def test_bounded_run_does_not_rewrite_global_indexes(self):
        # H1: --archive-only-notice must not replace Indice completo with a subset.
        fake = FakeRclone()
        with tempfile.TemporaryDirectory() as directory:
            transport = StubTransport(self.SOURCE, self.ATTACHMENTS, self.DOCUMENTS)
            with mock.patch.object(private_archive.PrivateArchive, "_run", fake):
                apt_cron.run_private_archive(transport, self.config(directory), dry_run=False)
                indexes_before = {k: v for k, v in fake.objects.items() if "INDICE" in k or "indice.json" in k}
                self.assertTrue(indexes_before)
                config = self.config(directory); config["archive_only_notice_ids"] = {"791962"}
                second = apt_cron.run_private_archive(transport, config, dry_run=False)
                indexes_after = {k: v for k, v in fake.objects.items() if "INDICE" in k or "indice.json" in k}
        self.assertEqual(second.get("indexes", 0), 0)
        self.assertEqual(indexes_after, indexes_before)

    @unittest.skipUnless(HAS_FITZ, "PyMuPDF required")
    @unittest.skipUnless(HAS_FITZ, "PyMuPDF required")
    def test_revalidation_regenerated_bytes_same_text_no_alert(self):
        # The source endpoint regenerates PDFs per download: different bytes,
        # same text. That must not raise a source-change alert.
        fitz = __import__("fitz")
        def real_pdf(text):
            doc = fitz.open(); page = doc.new_page()
            page.insert_text((72, 72), text * 8)
            body = doc.tobytes(); doc.close()
            return body
        original = real_pdf("Testo allegato originale abbastanza lungo. ")
        regenerated_doc = fitz.open(stream=original, filetype="pdf")
        regenerated_doc.set_metadata({"title": "Regenerated", "producer": "other"})
        regenerated = regenerated_doc.tobytes(); regenerated_doc.close()
        self.assertNotEqual(regenerated, original)
        self.assertEqual(private_archive.pdf_text_fingerprint(regenerated),
                         private_archive.pdf_text_fingerprint(original))
        documents = {
            "https://example.test/atto.pdf": real_pdf("Testo atto di prova abbastanza lungo. "),
            "https://example.test/allegato.pdf": original,
        }
        fake = FakeRclone()
        with tempfile.TemporaryDirectory() as directory:
            config = self.config(directory); config["archive_revalidate_days"] = 0
            transport = StubTransport(self.SOURCE, self.ATTACHMENTS, documents)
            with mock.patch.object(private_archive.PrivateArchive, "_run", fake):
                apt_cron.run_private_archive(transport, config, dry_run=False)
                transport.documents["https://example.test/allegato.pdf"] = regenerated
                second = apt_cron.run_private_archive(transport, config, dry_run=False)
                reg = json.loads((Path(directory) / "registry.json").read_text())
                entry = reg["notices"]["791962"]
        self.assertEqual(second.get("source_changed", 0), 0)
        self.assertNotIn("source_revision_alert", entry)

    @unittest.skipUnless(HAS_FITZ, "PyMuPDF required")
    def test_revalidation_legacy_row_converges_via_ced_text(self):
        # Legacy registry rows have no text_sha256. Revalidation must compare
        # against the verified Ced original once, store the fingerprint, and
        # not byte-alert on regenerated bytes with identical text.
        fitz = __import__("fitz")
        def real_pdf(text):
            doc = fitz.open(); page = doc.new_page()
            page.insert_text((72, 72), text * 8)
            body = doc.tobytes(); doc.close()
            return body
        original = real_pdf("Testo allegato originale abbastanza lungo. ")
        regenerated_doc = fitz.open(stream=original, filetype="pdf")
        regenerated_doc.set_metadata({"title": "Regenerated", "producer": "other"})
        regenerated = regenerated_doc.tobytes(); regenerated_doc.close()
        documents = {
            "https://example.test/atto.pdf": real_pdf("Testo atto di prova abbastanza lungo. "),
            "https://example.test/allegato.pdf": original,
        }
        fake = FakeRclone()
        with tempfile.TemporaryDirectory() as directory:
            config = self.config(directory); config["archive_revalidate_days"] = 0
            transport = StubTransport(self.SOURCE, self.ATTACHMENTS, documents)
            with mock.patch.object(private_archive.PrivateArchive, "_run", fake):
                apt_cron.run_private_archive(transport, config, dry_run=False)
                reg_path = Path(directory) / "registry.json"
                reg = json.loads(reg_path.read_text())
                for f in reg["notices"]["791962"]["files"]:
                    f.pop("text_sha256", None)
                    f.pop("page_sha256s", None)
                reg["notices"]["791962"].pop("content_checked_at", None)
                reg["digest"] = private_archive._registry_digest(reg)
                reg_path.write_text(json.dumps(reg))
                transport.documents["https://example.test/allegato.pdf"] = regenerated
                second = apt_cron.run_private_archive(transport, config, dry_run=False)
                reg2 = json.loads(reg_path.read_text())
                entry = reg2["notices"]["791962"]
                rows = {Path(f["path"]).name: f for f in entry["files"]}
        self.assertEqual(second.get("source_changed", 0), 0)
        self.assertNotIn("source_revision_alert", entry)
        self.assertEqual(rows["allegato.pdf"].get("page_sha256s"),
                         private_archive.pdf_page_fingerprints(original))

    @unittest.skipUnless(HAS_FITZ, "PyMuPDF required")
    def test_revalidation_rotated_url_matches_by_position(self):
        fitz = __import__("fitz")
        def real_pdf(text):
            doc = fitz.open(); page = doc.new_page()
            page.insert_text((72, 72), text * 8)
            body = doc.tobytes(); doc.close()
            return body
        original = real_pdf("Testo allegato originale abbastanza lungo. ")
        documents = {
            "https://example.test/atto.pdf": real_pdf("Testo atto di prova abbastanza lungo. "),
            "https://example.test/allegato.pdf": original,
        }
        fake = FakeRclone()
        with tempfile.TemporaryDirectory() as directory:
            config = self.config(directory); config["archive_revalidate_days"] = 0
            transport = StubTransport(self.SOURCE, self.ATTACHMENTS, documents)
            with mock.patch.object(private_archive.PrivateArchive, "_run", fake):
                apt_cron.run_private_archive(transport, config, dry_run=False)
                rotated = json.loads(json.dumps(self.ATTACHMENTS))
                rotated["results"][0]["files"][0]["downloadUrl"] = "https://example.test/allegato-v2.pdf"
                transport.documents["https://example.test/allegato-v2.pdf"] = real_pdf("Testo allegato cambiato completamente. ")
                transport.attachments = rotated
                second = apt_cron.run_private_archive(transport, config, dry_run=False)
                reg = json.loads((Path(directory) / "registry.json").read_text())
                entry = reg["notices"]["791962"]
        self.assertEqual(second.get("source_changed"), 1)
        # Rotated URL + changed content: revision archived separately with
        # the predecessor hint; original path untouched.
        self.assertNotIn("source_revision_alert", entry)
        revisions = entry.get("revisions", [])
        self.assertEqual(len(revisions), 1)
        self.assertEqual(revisions[0]["changes"][0]["expected_sha256"], __import__("hashlib").sha256(original).hexdigest())

    @unittest.skipUnless(HAS_FITZ, "PyMuPDF required")
    def _image_pdf(self, stamp_x, extra_page=False):
        fitz = __import__("fitz")
        doc = fitz.open(); page = doc.new_page()
        shape = page.new_shape()
        shape.draw_rect(fitz.Rect(stamp_x, 100, stamp_x + 120, 160))
        shape.finish(fill=(0.2, 0.2, 0.8)); shape.commit()
        page.insert_text((72, 72), "TIMBRO UFFICIO")
        if extra_page:
            doc.new_page()
        body = doc.tobytes(); doc.close()
        return body

    @unittest.skipUnless(HAS_FITZ, "PyMuPDF required")
    def test_revalidation_changed_scanned_image_same_watermark_alerts(self):
        # Same extracted text (watermark only), different page image: the
        # rendered-page fingerprint must catch it (text-only would not).
        fitz = __import__("fitz")
        original = self._image_pdf(100)
        changed = self._image_pdf(300)
        self.assertEqual(private_archive.pdf_text_fingerprint(original),
                         private_archive.pdf_text_fingerprint(changed))
        self.assertNotEqual(private_archive.pdf_page_fingerprints(original),
                            private_archive.pdf_page_fingerprints(changed))
        documents = {
            "https://example.test/atto.pdf": self._image_pdf(50),
            "https://example.test/allegato.pdf": original,
        }
        fake = FakeRclone()
        with tempfile.TemporaryDirectory() as directory:
            config = self.config(directory); config["archive_revalidate_days"] = 0
            transport = StubTransport(self.SOURCE, self.ATTACHMENTS, documents)
            with mock.patch.object(private_archive.PrivateArchive, "_run", fake):
                apt_cron.run_private_archive(transport, config, dry_run=False)
                transport.documents["https://example.test/allegato.pdf"] = changed
                second = apt_cron.run_private_archive(transport, config, dry_run=False)
        self.assertEqual(second.get("source_changed"), 1)

    @unittest.skipUnless(HAS_FITZ, "PyMuPDF required")
    def test_revalidation_added_page_alerts(self):
        fitz = __import__("fitz")
        def real_pdf(text):
            doc = fitz.open(); page = doc.new_page()
            page.insert_text((72, 72), text * 8)
            body = doc.tobytes(); doc.close()
            return body
        original = real_pdf("Testo allegato originale abbastanza lungo. ")
        grown_doc = fitz.open(stream=original, filetype="pdf")
        grown_doc.new_page()
        grown = grown_doc.tobytes(); grown_doc.close()
        documents = {
            "https://example.test/atto.pdf": real_pdf("Testo atto di prova abbastanza lungo. "),
            "https://example.test/allegato.pdf": original,
        }
        fake = FakeRclone()
        with tempfile.TemporaryDirectory() as directory:
            config = self.config(directory); config["archive_revalidate_days"] = 0
            transport = StubTransport(self.SOURCE, self.ATTACHMENTS, documents)
            with mock.patch.object(private_archive.PrivateArchive, "_run", fake):
                apt_cron.run_private_archive(transport, config, dry_run=False)
                transport.documents["https://example.test/allegato.pdf"] = grown
                second = apt_cron.run_private_archive(transport, config, dry_run=False)
        self.assertEqual(second.get("source_changed"), 1)

    @unittest.skipUnless(HAS_FITZ, "PyMuPDF required")
    def test_revalidation_missing_attachment_inventory_alerts(self):
        fitz = __import__("fitz")
        def real_pdf(text):
            doc = fitz.open(); page = doc.new_page()
            page.insert_text((72, 72), text * 8)
            body = doc.tobytes(); doc.close()
            return body
        documents = {
            "https://example.test/atto.pdf": real_pdf("Testo atto di prova abbastanza lungo. "),
            "https://example.test/allegato.pdf": real_pdf("Testo allegato originale abbastanza lungo. "),
        }
        fake = FakeRclone()
        with tempfile.TemporaryDirectory() as directory:
            config = self.config(directory); config["archive_revalidate_days"] = 0
            transport = StubTransport(self.SOURCE, self.ATTACHMENTS, documents)
            with mock.patch.object(private_archive.PrivateArchive, "_run", fake):
                apt_cron.run_private_archive(transport, config, dry_run=False)
                shrunk = json.loads(json.dumps(self.ATTACHMENTS))
                shrunk["results"][0]["files"] = []
                transport.attachments = shrunk
                second = apt_cron.run_private_archive(transport, config, dry_run=False)
                reg = json.loads((Path(directory) / "registry.json").read_text())
                entry = reg["notices"]["791962"]
        self.assertEqual(second.get("source_changed"), 1)
        revisions = entry.get("revisions", [])
        self.assertEqual(len(revisions), 1)
        kinds = [c.get("kind") for c in revisions[0]["changes"]]
        self.assertIn("inventory_missing", kinds)

    @unittest.skipUnless(HAS_FITZ, "PyMuPDF required")
    def test_revalidation_rotated_url_same_content_no_alert(self):
        fitz = __import__("fitz")
        def real_pdf(text):
            doc = fitz.open(); page = doc.new_page()
            page.insert_text((72, 72), text * 8)
            body = doc.tobytes(); doc.close()
            return body
        original = real_pdf("Testo allegato originale abbastanza lungo. ")
        regenerated_doc = fitz.open(stream=original, filetype="pdf")
        regenerated_doc.set_metadata({"title": "Regenerated", "producer": "other"})
        regenerated = regenerated_doc.tobytes(); regenerated_doc.close()
        documents = {
            "https://example.test/atto.pdf": real_pdf("Testo atto di prova abbastanza lungo. "),
            "https://example.test/allegato.pdf": original,
        }
        fake = FakeRclone()
        with tempfile.TemporaryDirectory() as directory:
            config = self.config(directory); config["archive_revalidate_days"] = 0
            transport = StubTransport(self.SOURCE, self.ATTACHMENTS, documents)
            with mock.patch.object(private_archive.PrivateArchive, "_run", fake):
                apt_cron.run_private_archive(transport, config, dry_run=False)
                rotated = json.loads(json.dumps(self.ATTACHMENTS))
                rotated["results"][0]["files"][0]["downloadUrl"] = "https://example.test/allegato-v2.pdf"
                transport.documents["https://example.test/allegato-v2.pdf"] = regenerated
                transport.attachments = rotated
                second = apt_cron.run_private_archive(transport, config, dry_run=False)
                reg = json.loads((Path(directory) / "registry.json").read_text())
                entry = reg["notices"]["791962"]
        self.assertEqual(second.get("source_changed", 0), 0)
        self.assertNotIn("source_revision_alert", entry)

    @unittest.skipUnless(HAS_FITZ, "PyMuPDF required")
    def test_reordered_attachments_no_alert_no_overwrite(self):
        fitz = __import__("fitz")
        def real_pdf(text):
            doc = fitz.open(); page = doc.new_page()
            page.insert_text((72, 72), text * 8)
            body = doc.tobytes(); doc.close()
            return body
        att2 = json.loads(json.dumps(self.ATTACHMENTS))
        att2["results"][0]["files"] = [
            {"mimeType": "application/pdf", "downloadUrl": "https://example.test/allegato.pdf"},
            {"mimeType": "application/pdf", "downloadUrl": "https://example.test/allegato2.pdf"},
        ]
        documents = {
            "https://example.test/atto.pdf": real_pdf("Testo atto di prova abbastanza lungo. "),
            "https://example.test/allegato.pdf": real_pdf("Testo allegato uno abbastanza lungo. "),
            "https://example.test/allegato2.pdf": real_pdf("Testo allegato due abbastanza lungo. "),
        }
        fake = FakeRclone()
        with tempfile.TemporaryDirectory() as directory:
            config = self.config(directory); config["archive_revalidate_days"] = 0
            transport = StubTransport(self.SOURCE, att2, documents)
            with mock.patch.object(private_archive.PrivateArchive, "_run", fake):
                apt_cron.run_private_archive(transport, config, dry_run=False)
                before = dict(fake.objects)
                swapped = json.loads(json.dumps(att2))
                swapped["results"][0]["files"] = list(reversed(swapped["results"][0]["files"]))
                transport.attachments = swapped
                second = apt_cron.run_private_archive(transport, config, dry_run=False)
                reg = json.loads((Path(directory) / "registry.json").read_text())
                entry = reg["notices"]["791962"]
        self.assertEqual(second.get("source_changed", 0), 0)
        self.assertNotIn("source_revision_alert", entry)
        for key, body in before.items():
            if key.endswith(("allegato.pdf", "allegato2.pdf")):
                self.assertEqual(fake.objects.get(key), body)

    def test_revalidation_html_error_body_is_inconclusive_not_changed(self):
        fitz = __import__("fitz")
        def real_pdf(text):
            doc = fitz.open(); page = doc.new_page()
            page.insert_text((72, 72), text * 8)
            body = doc.tobytes(); doc.close()
            return body
        documents = {
            "https://example.test/atto.pdf": real_pdf("Testo atto di prova abbastanza lungo. "),
            "https://example.test/allegato.pdf": real_pdf("Testo allegato atto di prova. "),
        }
        fake = FakeRclone()
        with tempfile.TemporaryDirectory() as directory:
            config = self.config(directory); config["archive_revalidate_days"] = 0
            transport = StubTransport(self.SOURCE, self.ATTACHMENTS, documents)
            with mock.patch.object(private_archive.PrivateArchive, "_run", fake):
                apt_cron.run_private_archive(transport, config, dry_run=False)
                transport.documents["https://example.test/allegato.pdf"] = b"<html>Impossibile visualizzare il file</html>"
                second = apt_cron.run_private_archive(transport, config, dry_run=False)
                reg = json.loads((Path(directory) / "registry.json").read_text())
                entry = reg["notices"]["791962"]
        self.assertEqual(second.get("source_changed", 0), 0)
        self.assertNotIn("source_revision_alert", entry)

    def test_render_readme_pdf_is_deterministic(self):
        import shutil as _shutil
        if not (_shutil.which("pandoc") and (_shutil.which("weasyprint") or _shutil.which("pdflatex"))):
            self.skipTest("pandoc + pdf engine required")
        text = "# Atto di prova\n\nImporto U00060 euro 5.000,00.\n"
        first = private_archive._render_readme_pdf(text)
        second = private_archive._render_readme_pdf(text)
        self.assertIsNotNone(first)
        self.assertEqual(first, second)

    @unittest.skipUnless(HAS_FITZ, "PyMuPDF required")
    def test_refresh_backfills_conversions_for_act_archived_before_conversions(self):
        # Regression: acts archived before per-act conversions existed only
        # got README.md/_tecnico refreshed (documents=[] -> no conversions),
        # so Ced never gained README.pdf or attachment .md. Refresh must read
        # the verified PDF bytes back from the remote, regenerate conversions
        # and upload only the new side files - source PDFs must not refetch.
        fitz = __import__("fitz")
        doc = fitz.open()
        page = doc.new_page()
        page.insert_text((72, 72), "Testo allegato atto di prova abbastanza lungo")
        real_pdf = doc.tobytes()
        doc.close()
        fake = FakeRclone()
        documents = dict(self.DOCUMENTS)
        documents["https://example.test/allegato.pdf"] = real_pdf
        with tempfile.TemporaryDirectory() as directory:
            transport = StubTransport(self.SOURCE, self.ATTACHMENTS, documents)
            with mock.patch.object(private_archive.PrivateArchive, "_run", fake):
                first = apt_cron.run_private_archive(transport, self.config(directory), dry_run=False)
                self.assertEqual(first["staged"], 1)
                # Simulate a pre-conversion archive: strip converted files and
                # their notes from the registry, keep source rows + verified.
                reg_path = Path(directory) / "registry.json"
                reg = json.loads(reg_path.read_text(encoding="utf-8"))
                entry = reg["notices"]["791962"]
                entry["files"] = [
                    f for f in entry["files"]
                    if Path(f["path"]).name.lower() in ("atto.pdf", "allegato.pdf")
                ]
                entry.pop("conversion_notes", None)
                entry.pop("readme_pdf_sha256", None)
                reg["digest"] = private_archive._registry_digest(reg)
                reg_path.write_text(json.dumps(reg))
                # Remote forgets the converted objects too (old archive state).
                for key in [k for k in list(fake.objects) if k.lower().endswith(("/readme.pdf", "/allegato.md"))]:
                    del fake.objects[key]
                fetched = len(transport.fetched)
                second = apt_cron.run_private_archive(transport, self.config(directory), dry_run=False)
                self.assertEqual(len(transport.fetched), fetched)  # no source refetch
                reg2 = json.loads(reg_path.read_text(encoding="utf-8"))
                names = {Path(f["path"]).name for f in reg2["notices"]["791962"]["files"]}
        self.assertEqual(second.get("readme_refreshed"), 1)
        self.assertIn("README.pdf", names)
        self.assertIn("allegato.md", names)
        readme_pdfs = [v for k, v in fake.objects.items() if k.endswith("/README.pdf")]
        self.assertEqual(len(readme_pdfs), 2)
        for body in readme_pdfs:
            self.assertEqual(body[:4], b"%PDF")
        mds = [v.decode() for k, v in fake.objects.items() if k.endswith("/allegato.md")]
        self.assertEqual(len(mds), 2)

    def test_live_run_emits_progress_to_stderr_before_each_act_finishes(self):
        # Regression: the 754-act run printed only once per finished act
        # (~2 min of silence each), so a live `docker logs -f` looked hung.
        # Progress must reach stderr (flush=True) at download and per-destination
        # upload/verify steps, while stdout stays JSON-only.
        fake = FakeRclone()
        with tempfile.TemporaryDirectory() as directory:
            transport = StubTransport(self.SOURCE, self.ATTACHMENTS, self.DOCUMENTS)
            with mock.patch.object(private_archive.PrivateArchive, "_run", fake):
                import contextlib
                import io

                stderr = io.StringIO()
                stdout = io.StringIO()
                with contextlib.redirect_stderr(stderr), contextlib.redirect_stdout(stdout):
                    apt_cron.run_private_archive(
                        transport, self.config(directory), dry_run=False
                    )
        lines = stderr.getvalue()
        self.assertIn("download", lines)
        self.assertIn("dropbox", lines)
        self.assertIn("drive", lines)
        self.assertIn("verificato", lines)
        self.assertNotIn("[archive]", stdout.getvalue())

    def test_folder_name_includes_responsible_and_title_excerpt(self):
        n = notice()
        n.update({
            "cntResponsabileProcedimento": "LAURINO ROBERTA",
            "title": "Impegno di spesa per gestione Carte di Credito e concorsi vari",
        })
        manifest = private_archive.build_manifest(n, "fp", [{"source_url": "https://example.test/a.pdf", "filename": "a.pdf", "content": b"a"}])
        folder = manifest["package_path"].split("/")[-1]
        self.assertTrue(folder.startswith("2026-11-25_244__LAURINO_ROBERTA__"), folder)
        self.assertIn("Impegno_di_spesa", folder)
        self.assertLessEqual(len(folder), 110)
        self.assertNotIn(" ", folder)

    def test_folder_name_omits_missing_responsible_and_title(self):
        n = notice()
        n.pop("cntResponsabileProcedimento", None)
        n["title"] = ""
        manifest = private_archive.build_manifest(n, "fp", [{"source_url": "https://example.test/a.pdf", "filename": "a.pdf", "content": b"a"}])
        self.assertEqual(manifest["package_path"].split("/")[-1], "2026-11-25_244")

    def test_unsafe_values_never_escape_the_package_path(self):
        manifest = private_archive.build_manifest(
            {"id": "../../etc", "year": "20/26", "number": "1 2", "category": "../x"},
            "fp",
            [
                {
                    "source_url": "https://example.test/a",
                    "filename": "../../etc/passwd",
                    "content": b"a",
                }
            ],
        )

        for part in manifest["package_path"].split("/"):
            self.assertNotIn("..", part)
            self.assertNotIn(" ", part)


if __name__ == "__main__":
    unittest.main()

class FakeDropboxHTTP:
    """In-memory Dropbox API fake with rev/strict-conflict semantics."""

    def __init__(self):
        self.objects = {}
        self.counter = 0
        self.fail_after_commit = False

    def __call__(self, method, url, headers, body):
        if url.endswith("/oauth2/token"):
            return 200, json.dumps({"access_token": "new-access", "expires_in": 14400}).encode()
        if getattr(self, "require_new_token", False) and headers.get("Authorization") != "Bearer new-access":
            return 401, b'{"error_summary": "expired_access_token/."}'
        arg = json.loads(headers.get("Dropbox-API-Arg") or "{}")
        if url.endswith("/files/get_metadata"):
            path = json.loads(body.decode())["path"]
            obj = self.objects.get(path)
            if obj is None:
                return 409, b'{"error_summary": "path/not_found/."}'
            return 200, json.dumps({"id": "id:" + path, "rev": obj["rev"]}).encode()
        if url.endswith("/files/download"):
            obj = self.objects.get(arg["path"])
            if obj is None:
                return 409, b'{"error_summary": "path/not_found/."}'
            return 200, obj["bytes"]
        if url.endswith("/files/upload"):
            path = arg["path"]
            mode = arg["mode"]
            obj = self.objects.get(path)
            if mode[".tag"] == "add" and obj is not None:
                return 409, b'{"error_summary": "path/conflict/file"}'
            if mode[".tag"] == "update" and (obj is None or obj["rev"] != mode["update"]):
                return 409, b'{"error_summary": "path/conflict/file"}'
            self.counter += 1
            rev = f"rev-{self.counter}"
            self.objects[path] = {"bytes": body, "rev": rev}
            if self.fail_after_commit:
                self.fail_after_commit = False
                raise ConnectionError("simulated ambiguous upload failure")
            return 200, json.dumps({"id": "id:" + path, "rev": rev}).encode()
        return 404, b"not found"


class RegistryBackendTest(unittest.TestCase):
    STATE_PATH = "/.apt-state/archive-registry.json"
    TOKEN = json.dumps(
        {
            "access_token": "access",
            "refresh_token": "refresh",
            "expiry": "2999-01-01T00:00:00Z",
        }
    )

    def make_backend(self, fake):
        return private_archive.DropboxRegistryBackend(
            self.STATE_PATH, token=self.TOKEN, http=fake
        )

    def test_dropbox_roundtrip_conditional_save_and_backup(self):
        fake = FakeDropboxHTTP()
        backend = self.make_backend(fake)
        registry = {"notices": {"1": {"notice_id": "1"}}}
        self.assertEqual(backend.initialize(registry), 1)
        self.assertTrue(registry["digest"])
        loaded, _rev = backend.load()
        loaded["notices"]["2"] = {"notice_id": "2"}
        self.assertEqual(backend.save(loaded), 2)
        self.assertIn(self.STATE_PATH + ".bak-1", fake.objects)
        again, _rev = self.make_backend(fake).load()
        self.assertEqual(again["generation"], 2)
        self.assertEqual(set(again["notices"]), {"1", "2"})

    def test_dropbox_stale_writer_conflict_never_overwrites(self):
        fake = FakeDropboxHTTP()
        first = self.make_backend(fake)
        first.initialize({"notices": {"1": {"notice_id": "1"}}})
        second = self.make_backend(fake)
        first_reg, _ = first.load()
        second_reg, _ = second.load()
        first_reg["notices"]["2"] = {"notice_id": "2"}
        first.save(first_reg)
        second_reg["notices"]["3"] = {"notice_id": "3"}
        with self.assertRaises(private_archive.RegistryConflictError):
            second.save(second_reg)
        remote, _ = self.make_backend(fake).load()
        self.assertEqual(set(remote["notices"]), {"1", "2"})

    def test_dropbox_ambiguous_upload_is_confirmed_by_readback(self):
        fake = FakeDropboxHTTP()
        backend = self.make_backend(fake)
        backend.initialize({"notices": {"1": {"notice_id": "1"}}})
        registry, _ = backend.load()
        registry["notices"]["2"] = {"notice_id": "2"}
        fake.fail_after_commit = True
        self.assertEqual(backend.save(registry), 2)
        remote, _ = self.make_backend(fake).load()
        self.assertEqual(remote["digest"], registry["digest"])

    def test_dropbox_missing_and_corrupt_registry_fail_closed(self):
        fake = FakeDropboxHTTP()
        backend = self.make_backend(fake)
        with self.assertRaises(private_archive.RegistryMissingError):
            backend.load()
        backend.initialize({"notices": {"1": {"notice_id": "1"}}})
        fake.objects[self.STATE_PATH]["bytes"] = json.dumps(
            {"version": 1, "generation": 1, "notices": {}, "digest": "bad"}
        ).encode()
        with self.assertRaises(private_archive.RegistryStateError):
            self.make_backend(fake).load()

    def test_local_backend_legacy_file_then_generation_digest(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "registry.json"
            path.write_text(json.dumps({"version": 1, "notices": {"9": {}}}))
            backend = private_archive.LocalRegistryBackend(path)
            registry, rev = backend.load()
            self.assertEqual(rev, 0)
            self.assertEqual(backend.save(registry), 1)
            saved = json.loads(path.read_text())
            self.assertEqual(saved["generation"], 1)
            self.assertEqual(saved["digest"], private_archive._registry_digest(saved))
            reloaded, _ = private_archive.LocalRegistryBackend(path).load()
            self.assertEqual(set(reloaded["notices"]), {"9"})

    def test_dropbox_restore_never_rolls_back_generation(self):
        fake = FakeDropboxHTTP()
        backend = self.make_backend(fake)
        backend.initialize({"notices": {"1": {"notice_id": "1"}}})
        gen1_bytes = fake.objects[self.STATE_PATH]["bytes"]
        registry, _ = backend.load()
        registry["notices"]["2"] = {"notice_id": "2"}
        backend.save(registry)
        self.assertEqual(backend.restore(gen1_bytes), 3)
        remote, _ = self.make_backend(fake).load()
        self.assertEqual(remote["generation"], 3)
        self.assertEqual(set(remote["notices"]), {"1"})
        self.assertIn(self.STATE_PATH + ".bak-2", fake.objects)

    def test_dropbox_401_refreshes_and_retries_once(self):
        fake = FakeDropboxHTTP()
        fake.require_new_token = True
        backend = private_archive.DropboxRegistryBackend(
            self.STATE_PATH, token=self.TOKEN, http=fake,
            client_id="cid", client_secret="sec",
        )
        backend.initialize({"notices": {"1": {"notice_id": "1"}}})
        other = private_archive.DropboxRegistryBackend(
            self.STATE_PATH, token=self.TOKEN, http=fake,
            client_id="cid", client_secret="sec",
        )
        registry, _ = other.load()
        self.assertEqual(set(registry["notices"]), {"1"})

    def test_local_backend_stale_writer_conflict(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "registry.json"
            first = private_archive.LocalRegistryBackend(path)
            reg0, _ = first.load()
            first.save(reg0)
            writer_a = private_archive.LocalRegistryBackend(path)
            reg_a, _ = writer_a.load()
            writer_b = private_archive.LocalRegistryBackend(path)
            reg_b, _ = writer_b.load()
            reg_a["notices"]["1"] = {}
            writer_a.save(reg_a)
            reg_b["notices"]["2"] = {}
            with self.assertRaises(private_archive.RegistryConflictError):
                writer_b.save(reg_b)

    def test_doctor_hosted_empty_checkout_uses_remote_backend(self):
        from types import SimpleNamespace

        fake = FakeDropboxHTTP()
        self.make_backend(fake).initialize({"notices": {"1": {"notice_id": "1"}}})

        def runner(args, capture_output=True, text=True, timeout=30):
            return SimpleNamespace(returncode=0, stdout="rclone v1.70.0\n", stderr="")

        with tempfile.TemporaryDirectory() as directory:
            config = {
                "archive_registry_path": str(Path(directory) / "missing" / "registry.json"),
                "source_url": "https://example.test/filter",
            }
            env = {
                "APT_ARCHIVE_STATE_BACKEND": "dropbox",
                "APT_ARCHIVE_STATE_PATH": self.STATE_PATH,
                "APT_ARCHIVE_STATE_DROPBOX_TOKEN": self.TOKEN,
            }
            with mock.patch.dict(os.environ, env):
                with mock.patch.object(private_archive, "_urllib_http", fake):
                    with mock.patch("shutil.which", return_value="/usr/bin/tool"):
                        result = apt_cron.run_archive_doctor(config, runner=runner)
        self.assertTrue(result["checks"]["registry"]["ok"])
        self.assertTrue(result["checks"]["state_backend"]["ok"])
        self.assertTrue(result["ok"])

    def test_require_remote_state_rejects_local_backend(self):
        with mock.patch.dict(
            os.environ,
            {"APT_REQUIRE_REMOTE_STATE": "1", "APT_ARCHIVE_STATE_BACKEND": "local"},
        ):
            with self.assertRaises(private_archive.RegistryStateError):
                private_archive.PrivateArchive(
                    Path("registry.json"),
                    Path("registry.lock"),
                    destinations=[],
                    runner=FakeRclone(),
                )

    def test_verify_notice_ok_then_missing_manifest(self):
        fake = FakeRclone()
        with tempfile.TemporaryDirectory() as directory:
            archive = private_archive.PrivateArchive(
                Path(directory) / "registry.json",
                Path(directory) / "registry.lock",
                [
                    {"name": "dropbox", "remote": "dropbox_archive", "root": "APT-Basilicata"},
                    {"name": "drive", "remote": "drive_archive", "root": "APT-Basilicata"},
                ],
                runner=fake,
            )
            documents = [
                {"source_url": "https://example.test/atto.pdf", "filename": "atto.pdf", "content": b"atto"},
                {"source_url": "https://example.test/allegato.pdf", "filename": "allegato.pdf", "content": b"allegato"},
            ]
            result = archive.stage_notice(notice(), "notice-fingerprint", documents)
            self.assertTrue(result["ok"])
            report = archive.verify_notice("791962")
            self.assertEqual(report["status"], "ok")
            self.assertEqual(
                {v["status"] for v in report["destinations"].values()}, {"ok"}
            )
            manifest_target = archive.target_for(
                archive.destinations[0], f"{report['package_path']}/_tecnico/manifest.json"
            )
            # A remote manifest that simply omits files must not verify.
            original_manifest = fake.objects[manifest_target]
            tampered = json.loads(original_manifest.decode())
            tampered["files"] = tampered["files"][:1]
            fake.objects[manifest_target] = json.dumps(tampered).encode()
            report = archive.verify_notice("791962")
            self.assertTrue(
                any(
                    f.startswith("missing from remote manifest")
                    for f in report["destinations"]["dropbox"]["findings"]
                )
            )
            fake.objects[manifest_target] = original_manifest
            del fake.objects[manifest_target]
            report = archive.verify_notice("791962")
            self.assertEqual(report["status"], "findings")
            self.assertEqual(report["destinations"]["dropbox"]["status"], "missing-manifest")


class FakeRclone:
    """In-memory stand-in for the real rclone runner (bytes in, bytes out)."""

    def __init__(self):
        self.objects = {}
        self.commands = []
        self.fail_rcat = set()
        self.expose_hashes = True
        self.corrupt_hashes = False

    def _hash_for(self, target, body):
        import hashlib

        if target.startswith("dropbox_archive:"):
            parts = [body[i:i + 4 * 1024 * 1024] for i in range(0, len(body), 4 * 1024 * 1024)] or [b""]
            digest = hashlib.sha256(b"".join(hashlib.sha256(p).digest() for p in parts)).hexdigest()
            return ("dropbox", "0" * 64 if self.corrupt_hashes else digest)
        digest = hashlib.sha256(body).hexdigest()
        return ("sha256", "0" * 64 if self.corrupt_hashes else digest)

    def __call__(self, command, input=None, timeout=None):
        self.commands.append((command, input))
        operation = command[1]
        target = command[-1]
        if operation == "lsjson":
            if target not in self.objects:
                return completed(command, stdout=b"[]")
            entry = {"Path": target.rsplit("/", 1)[-1], "Size": len(self.objects[target])}
            if "--hash" in command and self.expose_hashes and not self.corrupt_hashes:
                kind, digest = self._hash_for(target, self.objects[target])
                entry["Hashes"] = {kind: digest}
            elif "--hash" in command and self.corrupt_hashes:
                kind, digest = self._hash_for(target, self.objects[target])
                entry["Hashes"] = {kind: digest}
            return completed(command, stdout=json.dumps([entry]).encode())
        if operation == "cat":
            if target not in self.objects:
                return completed(command, 1, stderr=b"object not found")
            return completed(command, stdout=self.objects[target])
        if operation == "rcat":
            if target in self.fail_rcat:
                self.fail_rcat.remove(target)
                return completed(command, 1, stderr=b"temporary transport failure")
            self.objects[target] = input
            return completed(command)
        raise AssertionError(command)

    def rcat_targets(self):
        return [command[-1] for command, _ in self.commands if command[1] == "rcat"]


def notice():
    return {
        "id": 791962,
        "year": 2026,
        "number": 244,
        "category": "Delibera del Direttore Generale",
        "title": "Atto di prova",
        "cntDataNumeroPap": "2026-11-25",
        "published": "2026-11-25",
    }
