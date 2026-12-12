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
        fake = FakeRclone()
        with tempfile.TemporaryDirectory() as directory:
            archive = self.make_archive(directory, fake)
            with private_archive.single_writer(archive.lock_path):
                with self.assertRaises(RuntimeError):
                    archive.stage_notice(notice(), "fp", self.documents())

        self.assertEqual(fake.commands, [])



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

    def test_same_size_changed_content_is_reuploaded_and_verified(self):
        # Regression (live, act 799164): source PDF changed between runs with
        # identical size; Drive kept the old bytes and verify failed forever
        # because upload was skipped on size match. Content must be replaced.
        fake = FakeRclone()
        with tempfile.TemporaryDirectory() as directory:
            archive = self.make_archive(directory, fake)
            first = archive.stage_notice(notice(), "fp1", self.documents())
            self.assertTrue(first["ok"])
            changed = self.documents()
            changed[0] = dict(changed[0], content=b"XXXX")  # same size (4), new bytes
            second = archive.stage_notice(notice(), "fp2", changed)
        self.assertTrue(second["ok"], second)
        for record in second["destinations"].values():
            self.assertEqual(record["status"], "verified")
        drive_doc = [t for t in fake.objects if t.startswith("drive_archive:") and t.endswith("atto.pdf")][0]
        self.assertEqual(fake.objects[drive_doc], b"XXXX")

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
                reg_path.write_text(json.dumps(reg))
                fetched_after_first = len(transport.fetched)
                second = apt_cron.run_private_archive(transport, self.config(directory), dry_run=False)
        self.assertEqual(second.get("readme_refreshed"), 1)
        self.assertEqual(len(transport.fetched), fetched_after_first)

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
