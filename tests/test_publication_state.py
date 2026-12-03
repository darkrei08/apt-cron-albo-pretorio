import json
import tempfile
import unittest
from pathlib import Path

import apt_cron
import publication_state


class PublicationStateTest(unittest.TestCase):
    def test_state_from_index_marks_index_rows_as_already_sent(self):
        index = {
            "notices": [
                {
                    "id": 1,
                    "title": "Atto uno",
                    "detail_url": "https://example.test/dettaglio/1",
                    "document_url": "https://example.test/doc.pdf",
                    "attachment_urls": ["https://example.test/allegato.pdf"],
                }
            ]
        }

        state = publication_state.state_from_index(index)
        row = index["notices"][0]
        key = apt_cron.notice_key(row)

        self.assertEqual(state["notices"][key], apt_cron.fingerprint(row))
        self.assertEqual(state["sent_messages"][key], apt_cron.fingerprint(row))
        self.assertEqual(state["sent_documents"]["https://example.test/doc.pdf"], key)
        self.assertEqual(state["sent_documents"]["https://example.test/allegato.pdf"], key)
        self.assertEqual(state["attachments"][key]["document_url"], "https://example.test/doc.pdf")

    def test_telegram_index_round_trip_preserves_each_message_id_without_chat_id(self):
        url = "https://example.test/doc.pdf"
        state = apt_cron.empty_state()
        state["telegram_messages"] = {
            "3": [
                {
                    "fingerprint": "fp-1",
                    "text_message_id": 12,
                    "documents": {url: 13},
                }
            ]
        }
        state["chat_id"] = "private-destination"

        index = publication_state.telegram_index_from_state(state)
        seeded = publication_state.state_from_telegram_index(index)

        self.assertEqual(
            index,
            {
                "version": 1,
                "notices": {
                    "3": [
                        {
                            "fingerprint": "fp-1",
                            "text_message_id": 12,
                            "documents": [{"url": url, "message_id": 13}],
                        }
                    ]
                },
            },
        )
        self.assertNotIn("chat_id", json.dumps(index))
        self.assertEqual(seeded["sent_messages"], {"3": "fp-1"})
        self.assertEqual(seeded["sent_documents"], {url: "3"})
        self.assertEqual(seeded["telegram_messages"], state["telegram_messages"])

    def test_state_from_empty_telegram_index_does_not_infer_old_deliveries(self):
        state = publication_state.state_from_telegram_index({"version": 1, "notices": {}})

        self.assertEqual(state["sent_messages"], {})
        self.assertEqual(state["sent_documents"], {})
        self.assertEqual(state["telegram_messages"], {})

    def test_state_from_index_ignores_unsafe_links(self):
        index = {
            "notices": [
                {
                    "id": 2,
                    "detail_url": "file:///tmp/x",
                    "document_url": "file:///tmp/x.pdf",
                    "attachment_urls": ["javascript:alert(1)"],
                }
            ]
        }

        state = publication_state.state_from_index(index)
        key = apt_cron.notice_key(index["notices"][0])

        self.assertIsNone(state["attachments"][key]["document_url"])
        self.assertEqual(state["attachments"][key]["attachment_urls"], [])
        self.assertEqual(state["sent_documents"], {})

    def test_state_from_index_prefers_delivered_text_over_generated_index_membership(self):
        url = "https://example.test/doc.pdf"
        index = {
            "notices": [
                {
                    "id": 3,
                    "title": "Atto aggiornato",
                    "detail_url": "https://example.test/dettaglio/3",
                    "document_url": url,
                    "attachment_urls": [],
                }
            ]
        }
        stale = publication_state.state_from_index(index)
        key = apt_cron.notice_key(index["notices"][0])
        telegram_index = {
            "version": 1,
            "notices": {
                key: [
                    {
                        "fingerprint": "delivered-fingerprint",
                        "text_message_id": 12,
                        "documents": [{"url": url, "message_id": 13}],
                    }
                ]
            },
        }

        seeded = publication_state.state_from_index(index, telegram_index)

        self.assertEqual(stale["sent_messages"][key], apt_cron.fingerprint(index["notices"][0]))
        self.assertEqual(seeded["sent_messages"][key], "delivered-fingerprint")
        self.assertEqual(seeded["notices"][key], apt_cron.fingerprint(index["notices"][0]))
        self.assertEqual(seeded["sent_documents"], {url: key})

    def test_state_from_index_keeps_pending_pdfs_pending_when_the_ledger_tracks_the_notice(self):
        document = "https://example.test/doc.pdf"
        attachment = "https://example.test/allegato.pdf"
        index = {
            "notices": [
                {
                    "id": 3,
                    "detail_url": "https://example.test/dettaglio/3",
                    "document_url": document,
                    "attachment_urls": [attachment],
                }
            ]
        }
        key = apt_cron.notice_key(index["notices"][0])
        telegram_index = {
            "version": 1,
            "notices": {
                key: [
                    {
                        "fingerprint": "delivered-fingerprint",
                        "text_message_id": 12,
                        "documents": [{"url": document, "message_id": 13}],
                    }
                ]
            },
        }

        seeded = publication_state.state_from_index(index, telegram_index)

        self.assertEqual(seeded["sent_documents"], {document: key})
        self.assertEqual(seeded["sent_messages"][key], "delivered-fingerprint")

    def test_main_backfill_does_not_seed_deliveries_from_generated_index(self):
        telegram_index = {"version": 1, "notices": {}}
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            telegram_index_path = root / "telegram-index.json"
            state_path = root / "state.json"
            telegram_index_path.write_text(json.dumps(telegram_index), encoding="utf-8")

            result = publication_state.main(
                [
                    "--backfill",
                    "--telegram-index",
                    str(telegram_index_path),
                    "--state",
                    str(state_path),
                ]
            )
            state = json.loads(state_path.read_text(encoding="utf-8"))

        self.assertEqual(result, 0)
        self.assertEqual(state["notices"], {})
        self.assertEqual(state["sent_messages"], {})

    def test_main_exports_telegram_index_from_persisted_state(self):
        state = apt_cron.empty_state()
        state["telegram_messages"] = {
            "3": [{"fingerprint": "fp", "text_message_id": 12, "documents": {}}]
        }
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            state_path = root / "state.json"
            index_path = root / "telegram-index.json"
            apt_cron.save_state(state_path, state)

            result = publication_state.main(
                ["--state", str(state_path), "--export-telegram-index", str(index_path)]
            )
            index = json.loads(index_path.read_text(encoding="utf-8"))

        self.assertEqual(result, 0)
        self.assertEqual(index["notices"]["3"][0]["text_message_id"], 12)

    def test_main_writes_state_file(self):
        index = {"notices": [{"id": 3, "detail_url": "https://example.test/dettaglio/3"}]}
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            index_path = root / "index.json"
            state_path = root / "state.json"
            index_path.write_text(json.dumps(index), encoding="utf-8")

            self.assertEqual(
                publication_state.main(["--index", str(index_path), "--state", str(state_path)]),
                0,
            )
            state = json.loads(state_path.read_text(encoding="utf-8"))

        self.assertEqual(state["version"], 3)


if __name__ == "__main__":
    unittest.main()
