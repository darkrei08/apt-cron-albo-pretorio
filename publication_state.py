#!/usr/bin/env python3
"""Seed publication state from the committed generated index."""

import argparse
import json
import sys
from pathlib import Path

import apt_cron


def telegram_index_from_state(state):
    state = apt_cron.migrate_state(state)
    notices = {}
    for key, records in sorted(state["telegram_messages"].items()):
        notices[key] = [
            {
                "fingerprint": record["fingerprint"],
                "text_message_id": record.get("text_message_id"),
                "documents": [
                    {"url": url, "message_id": message_id}
                    for url, message_id in sorted(record.get("documents", {}).items())
                ],
            }
            for record in records
        ]
    return {"version": 1, "notices": notices}


def state_from_telegram_index(index):
    state = apt_cron.empty_state()
    if index is None:
        return state
    notices = index.get("notices")
    if not isinstance(notices, dict):
        raise RuntimeError("telegram index notices must be an object")
    for key, records in notices.items():
        if not isinstance(records, list):
            raise RuntimeError("telegram index notice entries must be lists")
        key = str(key)
        state["telegram_messages"][key] = []
        for record in records:
            if not isinstance(record, dict) or not record.get("fingerprint"):
                raise RuntimeError("telegram index delivery must include a fingerprint")
            documents = {}
            for document in record.get("documents", []):
                if not isinstance(document, dict):
                    raise RuntimeError("telegram index document must be an object")
                url = apt_cron.public_url(document.get("url"))
                message_id = document.get("message_id")
                if (
                    url
                    and isinstance(message_id, int)
                    and not isinstance(message_id, bool)
                    and message_id > 0
                ):
                    documents[url] = message_id
            text_message_id = record.get("text_message_id")
            if (
                not isinstance(text_message_id, int)
                or isinstance(text_message_id, bool)
                or text_message_id < 1
            ):
                text_message_id = None
            delivery = {
                "fingerprint": record["fingerprint"],
                "text_message_id": text_message_id,
                "documents": documents,
            }
            state["telegram_messages"][key].append(delivery)
            if delivery["text_message_id"]:
                state["notices"][key] = delivery["fingerprint"]
                state["sent_messages"][key] = delivery["fingerprint"]
            for url in documents:
                state["sent_documents"][url] = key
    return state


def write_telegram_index(path, state):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    apt_cron.save_state(path, telegram_index_from_state(state))


def state_from_index(index, telegram_index=None):
    rows = index.get("notices")
    if not isinstance(rows, list):
        raise RuntimeError("index notices must be a list")
    state = apt_cron.empty_state()
    for row in rows:
        key = apt_cron.notice_key(row)
        fingerprint = apt_cron.fingerprint(row)
        document_url = row.get("document_url")
        attachments = row.get("attachment_urls")
        links = {
            "document_url": document_url if apt_cron.public_url(document_url) else None,
            "attachment_urls": [
                url for url in (attachments or []) if apt_cron.public_url(url)
            ],
        }
        state["notices"][key] = fingerprint
        state["sent_messages"][key] = fingerprint
        state["attachments"][key] = links
        for url in [links["document_url"]] + links["attachment_urls"]:
            if url:
                state["sent_documents"][url] = key
    if telegram_index is not None:
        tracked = state_from_telegram_index(telegram_index)
        state["telegram_messages"] = tracked["telegram_messages"]
        # A delivered text ID outranks generated-index membership: a scheduled run that sent a
        # newer version but failed before rebuilding the index must not resend it.
        state["sent_messages"].update(tracked["sent_messages"])
        # Known deliveries replace inferred history for the same notice, so a PDF that failed
        # after the index was written stays pending and is retried.
        tracked_keys = set(tracked["telegram_messages"])
        state["sent_documents"] = {
            url: key
            for url, key in state["sent_documents"].items()
            if key not in tracked_keys
        }
        state["sent_documents"].update(tracked["sent_documents"])
    return state


def main(argv=None):
    parser = argparse.ArgumentParser(description="Seed or export Telegram publication state")
    parser.add_argument("--index", help="Generated notice index JSON")
    parser.add_argument("--telegram-index", help="Telegram message index JSON")
    parser.add_argument("--backfill", action="store_true", help="Seed from Telegram delivery history only")
    parser.add_argument("--state", required=True, help="State JSON path")
    parser.add_argument("--export-telegram-index", help="Export Telegram delivery history to this JSON path")
    args = parser.parse_args(argv)
    try:
        if args.export_telegram_index:
            state = apt_cron.load_state(args.state)
            if state is None:
                raise RuntimeError("publication state does not exist")
            write_telegram_index(args.export_telegram_index, state)
            return 0
        telegram_index = None
        if args.telegram_index and Path(args.telegram_index).exists():
            telegram_index = json.loads(Path(args.telegram_index).read_text(encoding="utf-8"))
        if args.backfill:
            state = state_from_telegram_index(telegram_index)
        else:
            if not args.index:
                parser.error("--index is required unless --backfill is used")
            index = json.loads(Path(args.index).read_text(encoding="utf-8"))
            state = state_from_index(index, telegram_index)
        apt_cron.save_state(args.state, state)
    except Exception as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
