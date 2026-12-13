import argparse
import hashlib
import html
import json
import mimetypes
import os
import re
import sys
import tempfile
import time
import unicodedata
from datetime import date, datetime, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen


HTTP_TIMEOUT = 20
DOCUMENT_UPLOAD_TIMEOUT = 120
TELEGRAM_RATE_LIMIT_ATTEMPTS = 6
TELEGRAM_RATE_LIMIT_MAX_DELAY = 60
USER_AGENT = "apt-cron/1.0"
# Telegram's documented document upload limit, also the in-memory fetch bound.
DOCUMENT_MAX_BYTES = 50 * 1024 * 1024


NOTICE_FIELDS = {
    "id": "id",
    "title": "cntTitle",
    "category": "cntNaturaAttoLabel",
    "sector": "cntSettoreProponenteLabel",
    "published": "cntDataInizioPubblicazione",
    "expires": "cntDataFinePubblicazione",
    "year": "cntAnnoNumeroPap",
    "number": "cntNumeroPap",
    "status": "status",
    "otypeId": "otypeId",
    "rootId": "rootId",
    "rootOtypeid": "rootOtypeid",
    "cntAutoritaMittente": "cntAutoritaMittente",
    "cntAnnoNumeroRpap": "cntAnnoNumeroRpap",
    "cntDataAnnullamento": "cntDataAnnullamento",
    "cntDataAnnullamentoTime": "cntDataAnnullamentoTime",
    "cntDataDocumentoOrigine": "cntDataDocumentoOrigine",
    "cntDataNumeroPap": "cntDataNumeroPap",
    "cntDataNumeroPapTime": "cntDataNumeroPapTime",
    "cntDataNumeroRpap": "cntDataNumeroRpap",
    "cntDataNumeroRpapTime": "cntDataNumeroRpapTime",
    "cntDataRigetto": "cntDataRigetto",
    "cntDataRigettoTime": "cntDataRigettoTime",
    "cntDate": "cntDate",
    "cntDocumentoOrigine": "cntDocumentoOrigine",
    "cntDurataPubblicazione": "cntDurataPubblicazione",
    "cntExternalId": "cntExternalId",
    "cntExternalOggetto": "cntExternalOggetto",
    "cntExternalSource": "cntExternalSource",
    "cntExternalStatus": "cntExternalStatus",
    "cntNaturaAtto": "cntNaturaAtto",
    "cntNoteAnnullamento": "cntNoteAnnullamento",
    "cntNoteRigetto": "cntNoteRigetto",
    "cntNumeri": "cntNumeri",
    "cntNumeroDocumentoOrigine": "cntNumeroDocumentoOrigine",
    "cntNumeroGara": "cntNumeroGara",
    "cntNumeroRpap": "cntNumeroRpap",
    "cntParentObjectId": "cntParentObjectId",
    "cntParentOtypeId": "cntParentOtypeId",
    "cntProponente": "cntProponente",
    "cntResponsabileProcedimento": "cntResponsabileProcedimento",
    "cntSettoreProponente": "cntSettoreProponente",
}

FIELD_LABELS = {
    "id": "ID",
    "title": "Titolo",
    "category": "Categoria",
    "sector": "Settore",
    "published": "Pubblicato il",
    "expires": "Scade il",
    "year": "Anno",
    "number": "Numero",
    "status": "Stato",
    "otypeId": "Tipo oggetto",
    "rootId": "Oggetto radice",
    "rootOtypeid": "Tipo oggetto radice",
    "cntAutoritaMittente": "Autorita mittente",
    "cntAnnoNumeroRpap": "Anno RPAP",
    "cntDataAnnullamento": "Data annullamento",
    "cntDataAnnullamentoTime": "Ora annullamento",
    "cntDataDocumentoOrigine": "Data documento di origine",
    "cntDataNumeroPap": "Data numero PAP",
    "cntDataNumeroPapTime": "Ora numero PAP",
    "cntDataNumeroRpap": "Data numero RPAP",
    "cntDataNumeroRpapTime": "Ora numero RPAP",
    "cntDataRigetto": "Data rigetto",
    "cntDataRigettoTime": "Ora rigetto",
    "cntDate": "Date",
    "cntDocumentoOrigine": "Documento di origine",
    "cntDurataPubblicazione": "Durata pubblicazione",
    "cntExternalId": "ID esterno",
    "cntExternalOggetto": "Oggetto esterno",
    "cntExternalSource": "Fonte esterna",
    "cntExternalStatus": "Stato esterno",
    "cntNaturaAtto": "Natura atto",
    "cntNoteAnnullamento": "Note annullamento",
    "cntNoteRigetto": "Note rigetto",
    "cntNumeri": "Numeri",
    "cntNumeroDocumentoOrigine": "Numero documento di origine",
    "cntNumeroGara": "Numero gara",
    "cntNumeroRpap": "Numero RPAP",
    "cntParentObjectId": "Oggetto padre",
    "cntParentOtypeId": "Tipo oggetto padre",
    "cntProponente": "Proponente",
    "cntResponsabileProcedimento": "Responsabile",
    "cntSettoreProponente": "Codice settore proponente",
}


def parse_source_response(response):
    if not isinstance(response, dict):
        raise RuntimeError("source response must be an object")
    results = response.get("results")
    if not isinstance(results, list) or any(not isinstance(item, dict) for item in results):
        raise RuntimeError("source response results must be a list of objects")
    return [{name: item.get(source) for name, source in NOTICE_FIELDS.items()} for item in results]


def _display_date(value):
    if not value:
        return ""
    try:
        return date.fromisoformat(str(value)).strftime("%d/%m/%Y")
    except ValueError:
        return str(value)


def _hashtag(value):
    normalized = unicodedata.normalize("NFKD", value or "")
    ascii_text = normalized.encode("ascii", "ignore").decode("ascii")
    return re.sub(r"[^A-Za-z0-9]+", "_", ascii_text).strip("_")


def load_state(path):
    if not os.path.exists(path):
        return None
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


def save_state(path, state):
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=directory, delete=False
        ) as handle:
            temporary = handle.name
            json.dump(state, handle, sort_keys=True, indent=2)
            handle.write("\n")
        os.replace(temporary, path)
    except Exception:
        if temporary:
            Path(temporary).unlink(missing_ok=True)
        raise


def fingerprint(notice):
    payload = json.dumps(notice, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def notice_key(notice):
    if notice.get("id") not in (None, ""):
        return str(notice["id"])
    for field in ("detail_url", "document_url", "attachment_urls"):
        value = notice.get(field)
        if isinstance(value, list):
            value = value[0] if value else None
        if value:
            return hashlib.sha256(str(value).encode("utf-8")).hexdigest()
    raise ValueError("notice has no stable identifier")


def empty_state():
    return {
        "version": 3,
        "notices": {},
        "attachments": {},
        "sent_documents": {},
        "sent_messages": {},
        "telegram_messages": {},
    }


def migrate_state(state):
    if state is None:
        return None
    migrated = empty_state()
    migrated["notices"] = dict(state.get("notices", {}))
    migrated["attachments"] = dict(state.get("attachments", {}))
    migrated["sent_documents"] = dict(state.get("sent_documents", {}))
    sent_messages = state.get("sent_messages")
    if sent_messages is None:
        # A legacy notice fingerprint alone does not prove its text message was sent:
        # first-run seeding also stored one. Only a notice whose document was uploaded
        # is known to have been announced, so seed just those and never flood the rest.
        documented = set(migrated["sent_documents"].values())
        sent_messages = {
            key: value
            for key, value in migrated["notices"].items()
            if key in documented
        }
    migrated["sent_messages"] = dict(sent_messages)
    migrated["telegram_messages"] = {
        key: [dict(record, documents=dict(record.get("documents", {}))) for record in records]
        for key, records in state.get("telegram_messages", {}).items()
    }
    return migrated


def select_changes(notices, state, archive=False):
    state = migrate_state(state)
    current = {notice_key(notice): fingerprint(notice) for notice in notices}
    if state is None:
        return [], dict(empty_state(), notices=current)

    previous = state["notices"]
    sent_messages = state["sent_messages"]
    changes = []
    for notice in notices:
        key = notice_key(notice)
        changed = current[key] != previous.get(key)
        unpublished_archive_notice = archive and sent_messages.get(key) != current[key]
        if not (changed or unpublished_archive_notice):
            continue
        was_update = key in previous
        if archive:
            was_update = was_update and sent_messages.get(key) == previous.get(key)
        changes.append((notice, was_update))
    return changes, dict(state, notices={**previous, **current})


def notice_query(today, nature_id, archive):
    criteria = [{"filterKey": "cntNaturaAtto", "operation": "eq", "value": nature_id}]
    if not archive:
        criteria.extend(
            [
                {
                    "filterKey": "cntDataFinePubblicazione",
                    "operation": "ge",
                    "value": today,
                },
                {
                    "filterKey": "cntDataInizioPubblicazione",
                    "operation": "le",
                    "value": today,
                },
            ]
        )
    criteria.extend(
        [
            {"filterKey": "cntExternalStatus", "operation": "nu", "value": ""},
            {"filterKey": "cntNumeroPap", "operation": "nn"},
            {"filterKey": "cntAnnoNumeroPap", "operation": "nn"},
        ]
    )
    return {"dataOption": "all", "papSearchCriteriaList": criteria}


def fetch_notices(transport, source_url, today, nature_id, size, archive=False):
    """Read the source; archive mode walks every page of the whole published history."""
    notices = []
    page = 0
    total_pages = 1
    while page < total_pages:
        url = f"{source_url}?page={page}&size={size}"
        response = transport.request("POST", url, notice_query(today, nature_id, archive))
        if not isinstance(response, dict):
            raise RuntimeError("source response must be an object")
        if response.get("error"):
            raise RuntimeError(response.get("errorMessage") or "source error")
        notices.extend(parse_source_response(response))
        # The source answers 404 past the last page, so totalPages is the only stop condition.
        if archive:
            total_pages = response.get("totalPages")
            if isinstance(total_pages, bool) or not isinstance(total_pages, int) or total_pages < 1:
                raise RuntimeError("source response totalPages must be a positive integer")
        else:
            total_pages = 1
        page += 1
    return notices


def fetch_attachments(transport, attachments_base, notice_id):
    empty = {"document_url": None, "attachment_urls": []}
    if notice_id in (None, ""):
        return empty
    url = f"{attachments_base.rstrip('/')}/{notice_id}"
    response = transport.request("GET", url)
    if not isinstance(response, dict):
        raise RuntimeError("attachments response must be an object")
    if response.get("error"):
        raise RuntimeError(response.get("errorMessage") or "attachments error")
    results = response.get("results")
    if not isinstance(results, list) or any(not isinstance(item, dict) for item in results):
        raise RuntimeError("attachments response results must be a list of objects")
    if not results:
        return empty
    root = results[0]
    document = root.get("documentoUnico")
    if document is not None and not isinstance(document, dict):
        raise RuntimeError("attachments response document must be an object or null")
    document = document or {}
    files = root.get("files")
    if files is not None and (
        not isinstance(files, list) or any(not isinstance(item, dict) for item in files)
    ):
        raise RuntimeError("attachments response files must be a list of objects or null")
    files = files or []
    document_url = (
        (public_url(document.get("downloadUrl")) or None)
        if document.get("mimeType") == "application/pdf"
        else None
    )
    attachment_urls = []
    for item in files:
        url = public_url(item.get("downloadUrl"))
        if url:
            attachment_urls.append(url)
    return {"document_url": document_url, "attachment_urls": attachment_urls}


def public_url(url):
    """Only absolute http(s) URLs may be fetched or published as links."""
    try:
        parts = urlsplit(str(url or ""))
    except ValueError:
        return ""
    if parts.scheme not in ("http", "https") or not parts.netloc:
        return ""
    return str(url)


def _header_value(value):
    # MIME header values must not carry a line break.
    return str(value).replace("\r", " ").replace("\n", " ")


def document_filename(document_url):
    name = Path(str(document_url or "").split("?", 1)[0]).name
    name = re.sub(r'[\\\x00-\x1f"]', "_", name)
    return name if name and Path(name).suffix else "document.pdf"


def publish_document(transport, telegram_url, chat_id, document_url, caption):
    content = transport.fetch_bytes(document_url)
    if len(content) > DOCUMENT_MAX_BYTES:
        raise RuntimeError(f"document exceeds {DOCUMENT_MAX_BYTES} bytes: {document_url}")
    response = transport.send_document(
        telegram_url,
        {"chat_id": chat_id, "caption": caption},
        document_filename(document_url),
        content,
    )
    if not response.get("ok"):
        raise RuntimeError(response.get("description") or "telegram document error")
    return response["result"]


INDEX_FIELDS = tuple(NOTICE_FIELDS) + ("detail_url", "document_url", "attachment_urls")

# Fields rendered as the identity block of an index entry instead of a label: value line.
INDEX_IDENTITY_FIELDS = ("published", "title", "number", "year")


def _field_rows(row, skip):
    for name in NOTICE_FIELDS:
        if name in skip:
            continue
        value = row.get(name)
        if value not in (None, ""):
            yield FIELD_LABELS[name], value


def build_index(notices):
    return {"notices": [{field: notice.get(field) for field in INDEX_FIELDS} for notice in notices]}


def write_index(directory, index):
    os.makedirs(directory, exist_ok=True)
    rows = index["notices"]
    (Path(directory) / "index.json").write_text(
        json.dumps(index, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    markdown = ["# APT Basilicata public notices index", ""]
    for row in rows:
        markdown.append(f"- {row['published'] or ''} - {row['title'] or ''}")
        markdown.append(f"  - Atto: {row['number'] or ''}/{row['year'] or ''}")
        for label, value in _field_rows(row, INDEX_IDENTITY_FIELDS):
            markdown.append(f"  - {label}: {value}")
        detail = public_url(row["detail_url"])
        markdown.append(
            f"  - [Atto ufficiale]({detail})" if detail else "  - Atto ufficiale: link non disponibile"
        )
        if row["document_url"]:
            document = public_url(row["document_url"])
            markdown.append(
                f"  - [PDF ufficiale]({document})"
                if document
                else "  - PDF ufficiale: link non disponibile"
            )
        for url in row["attachment_urls"] or []:
            attachment = public_url(url)
            markdown.append(
                f"  - [Allegato]({attachment})"
                if attachment
                else "  - Allegato: link non disponibile"
            )
    (Path(directory) / "index.md").write_text("\n".join(markdown) + "\n", encoding="utf-8")
    html_lines = [
        "<!doctype html>",
        '<html lang="it">',
        "<head><meta charset=\"utf-8\"><title>APT Basilicata public notices index</title></head>",
        "<body>",
        "<h1>APT Basilicata public notices index</h1>",
        "<ul>",
    ]
    for row in rows:
        html_lines.append(
            f"<li>{html.escape(str(row['published'] or ''))} - {html.escape(str(row['title'] or ''))}"
        )
        html_lines.append(
            f"<ul><li>Atto: {html.escape(str(row['number'] or ''))}/{html.escape(str(row['year'] or ''))}</li>"
        )
        for label, value in _field_rows(row, INDEX_IDENTITY_FIELDS):
            html_lines.append(f"<li>{html.escape(label)}: {html.escape(str(value))}</li>")
        detail = public_url(row["detail_url"])
        html_lines.append(
            f'<li><a href="{html.escape(detail, quote=True)}">Atto ufficiale</a></li>'
            if detail
            else "<li>Atto ufficiale: link non disponibile</li>"
        )
        if row["document_url"]:
            document = public_url(row["document_url"])
            html_lines.append(
                f'<li><a href="{html.escape(document, quote=True)}">PDF ufficiale</a></li>'
                if document
                else "<li>PDF ufficiale: link non disponibile</li>"
            )
        for url in row["attachment_urls"] or []:
            attachment = public_url(url)
            html_lines.append(
                f'<li><a href="{html.escape(attachment, quote=True)}">Allegato</a></li>'
                if attachment
                else "<li>Allegato: link non disponibile</li>"
            )
        html_lines.append("</ul></li>")
    html_lines.extend(["</ul>", "</body>", "</html>"])
    (Path(directory) / "index.html").write_text("\n".join(html_lines) + "\n", encoding="utf-8")


def enrich_notices(
    transport, notices, state, attachments_base, detail_base, tolerate_errors=False
):
    state = migrate_state(state) or empty_state()
    enriched = []
    attachments = dict(state["attachments"])
    errors = {}
    for notice in notices:
        item = dict(notice)
        key = notice_key(item)
        if item.get("id") not in (None, ""):
            item["detail_url"] = build_detail_url(detail_base, item["id"])
        cached = attachments.get(key)
        # The stored fingerprint was taken with the cached links applied, so it still
        # matches only while the source metadata is unchanged. A changed notice may have
        # gained or replaced an official document, so its links are refetched instead of reused.
        unchanged = cached is not None and state["notices"].get(key) == fingerprint(
            {**item, **cached}
        )
        if unchanged:
            links = cached
        else:
            try:
                links = fetch_attachments(transport, attachments_base, item.get("id"))
            except (OSError, RuntimeError, ValueError) as error:
                if not tolerate_errors:
                    raise
                errors[key] = str(error)
                links = {"document_url": None, "attachment_urls": []}
        item.update(links)
        if key not in errors:
            attachments[key] = links
        enriched.append(item)
    return enriched, attachments, errors


def fetch_enriched_notices(transport, config, state):
    notices = fetch_notices(
        transport,
        config["source_url"],
        config["today"],
        config["nature_id"],
        config["size"],
        archive=bool(config.get("archive")),
    )
    return enrich_notices(
        transport,
        notices,
        state,
        config["attachments_base"],
        config["detail_base"],
        tolerate_errors=bool(config.get("archive")),
    )


def refresh_index(transport, config):
    notices, _, _ = fetch_enriched_notices(transport, config, None)
    write_index(config["index_dir"], build_index(notices))
    return {"notices": len(notices)}


def publication_order(changes):
    """Oldest first, so the newest act is always the last message in the chat."""
    # The source answers newest first, so reversing puts the same-day acts oldest first too.
    return sorted(reversed(changes), key=lambda change: change[0].get("published") or "")


def run_once(transport, config):
    state = migrate_state(load_state(config["state_path"]))
    archive = bool(config.get("archive"))
    if archive and state is None:
        # A backfill exists to publish the archive, so a missing state seeds nothing.
        state = empty_state()
    notices, attachments, attachment_errors = fetch_enriched_notices(transport, config, state)
    changes, next_state = select_changes(notices, state, archive=archive)
    changes = [
        (notice, was_update)
        for notice, was_update in changes
        if notice_key(notice) not in attachment_errors
    ]
    dry_run = bool(config.get("dry_run"))
    previous_sent = state["sent_messages"] if state else {}
    # A document retry is not a new publication: only count content not announced before.
    published = sum(
        1
        for notice, _ in changes
        if previous_sent.get(notice_key(notice)) != next_state["notices"][notice_key(notice)]
    )
    updated = {notice_key(notice): was_update for notice, was_update in changes}
    if dry_run:
        sent_documents = state["sent_documents"] if state else {}
        pending_documents = 0
        for notice in notices:
            key = notice_key(notice)
            if key in attachment_errors:
                continue
            # A live run retries documents only after the notice is announced.
            if key in updated or previous_sent.get(key) == next_state["notices"][key]:
                pending_documents += len(missing_documents(notice, sent_documents))
        result = {"notices": len(notices), "published": published, "dry_run": True}
        if pending_documents:
            result["pending_documents"] = pending_documents
        if attachment_errors:
            result["attachment_errors"] = len(attachment_errors)
        return result

    previous_notices = state["notices"] if state else {}
    working = empty_state()
    working["notices"] = dict(previous_notices)
    working["attachments"] = dict(state["attachments"]) if state else {}
    working["sent_documents"] = dict(state["sent_documents"]) if state else {}
    working["sent_messages"] = dict(previous_sent)
    working["telegram_messages"] = {
        key: [dict(record, documents=dict(record.get("documents", {}))) for record in records]
        for key, records in (state or {}).get("telegram_messages", {}).items()
    }
    # A first run only seeds: write state once at the end so an interruption
    # cannot leave a partial seed that the next run treats as a real state.
    seeding = state is None and not archive

    document_errors = {}
    for notice, _ in publication_order(
        [(notice, notice_key(notice) in updated) for notice in notices]
    ):
        key = notice_key(notice)
        if key in attachment_errors:
            continue
        current = next_state["notices"][key]
        if key in updated and working["sent_messages"].get(key) != current:
            text = format_message(
                notice,
                config["detail_base"],
                updated=updated[key],
                archived=archive,
                today=config["today"],
            )
            response = publish_message(transport, config["telegram_url"], config["chat_id"], text)
            record_telegram_message(working, key, current, response)
            working["sent_messages"][key] = current
            save_state(config["state_path"], working)

        # A seeded notice has no published message, so it uploads no documents. Any notice
        # with a sent message retries the URLs it is still missing.
        missing = []
        if working["sent_messages"].get(key) == current:
            missing = missing_documents(notice, working["sent_documents"])
        document_failed = False
        for url in missing:
            try:
                response = publish_document(
                    transport,
                    config["document_base"],
                    config["chat_id"],
                    url,
                    document_caption(notice),
                )
                record_telegram_message(working, key, current, response, document_url=url)
            except (OSError, RuntimeError, ValueError) as error:
                document_errors[key] = str(error)
                document_failed = True
                break
            working["sent_documents"][url] = key
            save_state(config["state_path"], working)

        # Every required document succeeded, so this fingerprint is safe to commit.
        if document_failed:
            continue
        if working["notices"].get(key) != current:
            working["notices"][key] = current
            working["attachments"][key] = attachments[key]
            if not seeding:
                save_state(config["state_path"], working)

    if not archive:
        write_index(config["index_dir"], build_index(notices))
    save_state(config["state_path"], working)
    result = {"notices": len(notices), "published": published, "dry_run": False}
    if attachment_errors:
        result["attachment_errors"] = len(attachment_errors)
    if document_errors:
        result["document_errors"] = len(document_errors)
    return result


def missing_documents(notice, sent_documents):
    pdf_urls = [notice.get("document_url")] + list(notice.get("attachment_urls") or [])
    pdf_urls = list(dict.fromkeys(url for url in pdf_urls if url))
    return [url for url in pdf_urls if url not in sent_documents]


def private_archive_destinations():
    """The two independent copies the operator owns. Neither is Telegram."""
    return [
        {
            "name": "dropbox",
            "remote": os.environ.get("APT_ARCHIVE_DROPBOX_REMOTE", "dropbox_archive"),
            "root": os.environ.get("APT_ARCHIVE_DROPBOX_ROOT", "/Ced"),
        },
        {
            "name": "drive",
            "remote": os.environ.get("APT_ARCHIVE_DRIVE_REMOTE", "drive_archive"),
            "root": os.environ.get("APT_ARCHIVE_DRIVE_ROOT", "Ced"),
        },
    ]


def notice_document_urls(notice):
    urls = [notice.get("document_url")] + list(notice.get("attachment_urls") or [])
    return list(dict.fromkeys(url for url in urls if public_url(url)))


def archive_outcome(result):
    """CUT-11 outcome contract for archive runs.

    SUCCESS: work completed, nothing unresolved. NO_CHANGES: nothing was
    pending. PARTIAL: bounded progress made or retryable blockers remain
    (expected on hosted bounded runs; CLI still exits 0, outcome is in the
    JSON/summary). FAILED: failures recorded and nothing staged (CLI
    exits 1). BLOCKED is reserved for preflight/auth gates (doctor).
    """
    if result.get("archive_errors") and not result.get("staged"):
        return "FAILED"
    if (
        result.get("archive_errors")
        or result.get("attachment_blocked")
        or result.get("bounded_stop")
        or result.get("unresolved_revisions")
    ):
        return "PARTIAL"
    if not result.get("pending") and not result.get("staged") and not result.get("readme_refreshed"):
        return "NO_CHANGES"
    return "SUCCESS"


def run_archive_doctor(config, runner=None):
    """Read-only authenticated preflight (CUT-06): prove rclone, both
    remotes, conversion tools, registry and source config BEFORE any
    transfer. Never prints tokens or provider config; errors are redacted
    and truncated. `runner` is injectable for tests."""
    import shutil
    import subprocess

    if runner is None:
        runner = subprocess.run
    checks = {}

    def _probe(args, timeout=30):
        try:
            r = runner(args, capture_output=True, text=True, timeout=timeout)
            return r.returncode or 0, r.stdout or "", r.stderr or ""
        except Exception as error:  # noqa: BLE001 - doctor reports, never raises
            return 1, "", str(error)

    def _clean(text):
        import re

        cleaned = redact_credentials(text, "")
        cleaned = re.sub(r"(?i)(token|client[_-]?secret|authorization)([=: ]+)\S+", r"\1\2[REDACTED]", cleaned)
        return cleaned[:200]

    rc, out, _err = _probe(["rclone", "version"])
    checks["rclone"] = {"ok": rc == 0, "detail": (out.splitlines() or [""])[0][:120]}
    tools = {name: shutil.which(name) for name in ("pandoc", "tesseract")}
    checks["conversion_tools"] = {
        "ok": all(tools.values()),
        "detail": ", ".join(f"{k}={'ok' if v else 'MISSING'}" for k, v in tools.items()),
    }
    reg_path = config.get("archive_registry_path", "")
    _kind = (os.environ.get("APT_ARCHIVE_STATE_BACKEND", "local") or "local").strip().lower()
    if _kind != "local":
        # A fresh hosted checkout has no local state/ file; the remote
        # backend health check below is the registry proof.
        checks["registry"] = {"ok": True, "detail": f"remote backend ({_kind}); see state_backend"}
    elif not reg_path or not Path(reg_path).exists():
        checks["registry"] = {"ok": True, "detail": "absent (empty registry)"}
    else:
        try:
            reg = json.loads(Path(reg_path).read_text(encoding="utf-8"))
            checks["registry"] = {"ok": True, "detail": f"{len(reg.get('notices', {}))} notices"}
        except Exception as error:  # noqa: BLE001
            checks["registry"] = {"ok": False, "detail": _clean(error)}
    try:
        import private_archive as _pa

        _backend = _pa.make_registry_backend(reg_path or "state/archive-registry.json")
        _health = _backend.health()
        checks["state_backend"] = {
            "ok": True,
            "detail": (
                f"{_health['backend']} generation={_health.get('generation')} "
                f"notices={_health.get('notices')}"
            ),
        }
    except Exception as error:  # noqa: BLE001
        checks["state_backend"] = {"ok": False, "detail": _clean(error)}
    for dest in private_archive_destinations():
        target = f"{dest.get('remote', '')}:{dest.get('root', '')}"
        rc, _out, err = _probe(["rclone", "lsd", target])
        if rc == 0:
            detail = target
        else:
            lines = [ln for ln in err.strip().splitlines() if ln.strip()]
            detail = _clean(lines[-1] if lines else "lsd failed")
        checks[f"remote_{dest.get('name', '?')}"] = {"ok": rc == 0, "detail": detail}
    checks["source_url"] = {
        "ok": bool(config.get("source_url")),
        "detail": str(config.get("source_url", ""))[:80],
    }
    return {"ok": all(c["ok"] for c in checks.values()), "checks": checks}


def run_private_archive(transport, config, dry_run=False):
    """Whole-run single-writer lock: revalidation/refresh/stage saves must
    never interleave with another process holding a stale registry snapshot.
    stage_notice/refresh_readme re-acquire the same lock reentrantly."""
    import private_archive as _pa

    if dry_run:  # read-only: take no lock, create no lock file
        return _run_private_archive_locked(transport, config, dry_run)
    registry_path = Path(config["archive_registry_path"])
    lock_path = Path(config["archive_lock_path"] or f"{registry_path}.lock")
    with _pa.single_writer(lock_path):
        return _run_private_archive_locked(transport, config, dry_run)


def _run_private_archive_locked(transport, config, dry_run=False):
    """Copy the official documents into the private Dropbox and Drive remotes.

    Document bytes are fetched into memory and fed to `rclone rcat`; nothing is
    written to disk and nothing is sent to Telegram (ADR 0017, ADR 0018).
    """
    import private_archive

    registry_path = Path(config["archive_registry_path"])
    archive = private_archive.PrivateArchive(
        registry_path=registry_path,
        lock_path=Path(config["archive_lock_path"] or f"{registry_path}.lock"),
        destinations=private_archive_destinations(),
    )
    _run_started = time.monotonic()
    notices, _, attachment_errors = fetch_enriched_notices(transport, config, None)
    only_ids = {str(x) for x in (config.get("archive_only_notice_ids") or set())}
    if only_ids:
        notices = [n for n in notices if notice_key(n) in only_ids]
        listed = {notice_key(n) for n in notices}
        missing = sorted(only_ids - listed)
        if missing:
            raise RuntimeError(f"archive notice id not found in source: {', '.join(missing)}")
    registry = archive.load_registry()
    destination_names = {item["name"] for item in archive.destinations}

    def already_verified(notice):
        entry = registry["notices"].get(notice_key(notice)) or {}
        destinations = entry.get("destinations") or {}
        # Destination records must attest the CURRENT entry manifest digest:
        # stage_notice saves the new digest before transferring, so a crash
        # mid-transfer would otherwise leave stale "verified" records that
        # make a partial package look complete forever.
        return (
            entry.get("fingerprint") == fingerprint(notice)
            and set(destinations) == destination_names
            and all(item.get("status") == "verified" for item in destinations.values())
            and all(item.get("manifest_digest") == entry.get("manifest_digest")
                    for item in destinations.values())
        )

    def _oldest_first_key(notice):
        number = notice.get("number")
        try:
            number_key = (0, int(number), "")
        except (TypeError, ValueError):
            number_key = (1, 0, str(number or ""))
        return (
            str(notice.get("published") or notice.get("cntDataNumeroPap") or ""),
            number_key,
            str(notice.get("id") or ""),
        )

    # Oldest act first: the source answers newest-first, so reverse into
    # publication order (same rule as Telegram publication_order).
    ordered = sorted(notices, key=_oldest_first_key)
    pending = [
        notice
        for notice in ordered
        if notice_key(notice) not in attachment_errors and not already_verified(notice)
    ]
    # Source freshness (separate from conversion caching): already_verified
    # only sees notice metadata, so a PDF changed at the same URL would be
    # skipped forever. Re-download and hash-compare due acts on a cadence
    # (default 30 days, config archive_revalidate_days / env
    # APT_ARCHIVE_REVALIDATE_DAYS, 0 = every run). HTTP validators are not
    # assumed: the source download endpoint does not reliably serve them
    # (observed 200 text/html for a removed file), so bytes are the proof.
    # A mismatch never overwrites the preserved original: it is flagged
    # in the registry as source_revision_alert for the operator.
    try:
        _revalidate_days = int(config.get("archive_revalidate_days",
                                          os.environ.get("APT_ARCHIVE_REVALIDATE_DAYS", "30")))
    except (TypeError, ValueError):
        _revalidate_days = 30
    try:
        _max_actions = int(config.get("archive_max_actions",
                                      os.environ.get("APT_ARCHIVE_MAX_ACTIONS", "0") or 0))
    except (TypeError, ValueError):
        _max_actions = 0
    try:
        _max_runtime_seconds = int(
            config.get(
                "archive_max_runtime_seconds",
                os.environ.get("APT_ARCHIVE_MAX_RUNTIME_SECONDS", "0") or 0,
            )
        )
    except (TypeError, ValueError) as error:
        raise RuntimeError(f"invalid APT_ARCHIVE_MAX_RUNTIME_SECONDS: {error}") from error
    _actions_done = [0]

    def _unresolved_revisions():
        try:
            fresh = archive.load_registry()
        except Exception:
            return 0
        return sum(
            1
            for entry in (fresh.get("notices") or {}).values()
            if isinstance(entry, dict) and entry.get("source_revision_alert")
        )

    def _action_slot():
        # Bounded execution (CUT-07): stop cleanly at the action limit so a
        # hosted job exits PARTIAL with checkpoints saved instead of being
        # killed at the platform deadline.
        if result.get("bounded_stop"):
            return False
        if _max_runtime_seconds and time.monotonic() - _run_started > _max_runtime_seconds:
            result["bounded_stop"] = True
            return False
        if _max_actions and _actions_done[0] >= _max_actions:
            result["bounded_stop"] = True
            return False
        _actions_done[0] += 1
        return True
    def content_revalidation_due(notice):
        if not already_verified(notice):
            return False
        if _revalidate_days <= 0:
            return True
        raw = (registry["notices"].get(notice_key(notice)) or {}).get("content_checked_at")
        if not raw:
            return True
        try:
            checked = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
        except ValueError:
            return True
        if checked.tzinfo is None:
            checked = checked.replace(tzinfo=timezone.utc)
        return (datetime.now(timezone.utc) - checked).days >= _revalidate_days
    revalidation_due = [
        notice for notice in ordered
        if notice_key(notice) not in attachment_errors and content_revalidation_due(notice)
    ]
    # Already-verified acts whose README format is stale get sheet-only refresh.
    def readme_stale(notice):
        entry = registry["notices"].get(notice_key(notice)) or {}
        if not already_verified(notice):
            return False
        # Mirror build_manifest exactly (normalized number/year): raw
        # notice values made every act look stale on every run.
        _day = private_archive._notice_day(notice)
        expected = private_archive.build_readme(notice, {
            "act_number": private_archive._notice_number(notice.get("number")),
            "act_year": private_archive._notice_year(notice, _day),
            "act_date": _day,
            "files": [
                {"path": _p.name, "size": _f.get("size", 0)}
                for _f in entry.get("files", [])
                for _p in [Path(_f.get("path", ""))]
            ],
            "package_path": entry.get("package_path", ""),
        })
        import hashlib as _h
        if entry.get("readme_canonical_sha256"):
            if entry["readme_canonical_sha256"] != private_archive._readme_canonical_sha256(expected):
                return True
        elif entry.get("readme_sha256") != _h.sha256(expected.encode()).hexdigest():
            return True
        # Acts archived before per-act conversions existed lack README.pdf
        # (and <stem>.md per PDF): stale even when the sheet text is current,
        # so refresh_readme backfills the converted side files.
        names = {Path(_f.get("path", "")).name.lower() for _f in entry.get("files", [])}
        notes = entry.get("conversion_notes") or []
        if "readme.pdf" not in names and not any(
            str(n).lower().startswith("readme.pdf:") for n in notes
        ):
            return True
        for name in names:
            if name.endswith(".pdf") and name != "readme.pdf":
                stem_md = f"{Path(name).stem}.md"
                if stem_md not in names and not any(
                    str(n).lower().startswith(stem_md) for n in notes
                ):
                    return True
        # Converter/OCR fingerprint changed (or legacy entry without one):
        # conversions regenerate once, then refresh_readme's cache skips.
        source_rows = {}
        for _f in entry.get("files", []):
            _nm = Path(_f.get("path", "")).name
            _low = _nm.lower()
            # Mirror refresh_readme: generated conversions have no source URL;
            # a same-named source attachment with a URL stays a source.
            if _f.get("source_url") is None and (
                _low == "readme.pdf" or (_low.endswith(".md") and _low != "readme.md")
            ):
                continue
            source_rows.setdefault(_nm, {"path": _nm, "sha256": _f.get("sha256")})
        expected_fp = private_archive.conversion_fingerprint_for(list(source_rows.values()))
        if expected_fp and entry.get("conversion_fingerprint") != expected_fp:
            return True
        return False

    from pathlib import Path as _Path
    refresh = [
        notice for notice in ordered
        if notice_key(notice) not in attachment_errors and readme_stale(notice)
    ]
    result = {
        "notices": len(notices),
        "pending": len(pending),
        "readme_refreshed": 0,
        "staged": 0,
        "dry_run": dry_run,
        "revalidation_due": len(revalidation_due),
        "source_changed": 0,
        "bounded_stop": False,
        "unresolved_revisions": 0,
    }
    if attachment_errors:
        result["attachment_errors"] = len(attachment_errors)
    # Honest partition of the source denominator: pending excludes
    # attachment-error notices, so they must not be counted as verified
    # (754 source vs 743 registry was exactly this gap: 11 acts blocked at
    # fetch time, never staged, silently relabelled as already verified).
    verified_count = sum(
        1 for notice in ordered
        if notice_key(notice) not in attachment_errors and already_verified(notice)
    )
    result["already_verified"] = verified_count
    result["attachment_blocked"] = len(attachment_errors)
    if not dry_run and attachment_errors:
        # Durable visibility for blocked notices: a minimal registry row
        # with the error marker keeps them in every denominator and makes
        # transient vs terminal failures inspectable. A later successful
        # stage clears the marker (stage_notice pops it).
        by_key = {notice_key(n): n for n in ordered}
        _stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
        for _key, _msg in attachment_errors.items():
            _entry = registry["notices"].setdefault(str(_key), {})
            _entry["notice_id"] = str(_key)
            if not _entry.get("fingerprint") and _key in by_key:
                _entry["fingerprint"] = fingerprint(by_key[_key])
            _entry.setdefault("destinations", {})
            _entry["attachment_error"] = {"at": _stamp, "error": str(_msg)[:500]}
        archive.save_registry(registry)
    total = len(pending)
    started = time.monotonic()

    def progress(message):
        # Human-readable live progress on stderr; stdout stays JSON-only (see main()).
        print(f"[archive] {message}", file=sys.stderr, flush=True)

    progress(
        f"atti totali={len(notices)} da copiare={total} "
        f"gia verificati={verified_count} "
        f"bloccati_allegati={len(attachment_errors)} dry_run={dry_run}"
    )
    if dry_run:
        progress("dry-run: nessun trasferimento")
        result["readme_pending"] = len(refresh)
        result["unresolved_revisions"] = _unresolved_revisions()
        return result

    def _store_revision(notice, documents, changes):
        """Archive a confirmed source revision under revision-<n>/ (original
        package path untouched) and record it in entry.revisions.

        Returns True only when every destination verified the revision.
        Idempotent per change signature: a retry of the same detected
        change reuses the same revision path/record instead of duplicating.
        """
        key = notice_key(notice)
        _reg = archive.load_registry()
        _target = _reg["notices"].setdefault(key, {})
        _base_path = _target.get("package_path") or (_target.get("package_path") or "")
        if not _base_path:
            _target["source_revision_alert"] = {
                "detected_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "changes": changes,
            }
            archive.save_registry(_reg)
            return False
        _signature = hashlib.sha256(json.dumps(changes, sort_keys=True).encode()).hexdigest()
        _revisions = _target.setdefault("revisions", [])
        _existing = next((r for r in reversed(_revisions) if r.get("signature") == _signature), None)
        if _existing is not None:
            _rev_no = _existing["revision"]
            _rev_path = _existing["package_path"]
        else:
            _rev_no = len(_revisions) + 1
            _rev_path = f"{_base_path}/revision-{_rev_no}"
        _stored = False
        try:
            _manifest = private_archive.build_manifest(
                notice, fingerprint(notice), documents, package_path_override=_rev_path
            )
            _records = {d["name"]: archive.transfer(d, _manifest) for d in archive.destinations}
            _record = {
                "revision": _rev_no,
                "package_path": _rev_path,
                "signature": _signature,
                "detected_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "changes": changes,
                "manifest_digest": _manifest["manifest_digest"],
                "destinations": _records,
            }
            if _existing is not None:
                _revisions[_revisions.index(_existing)] = _record
            else:
                _revisions.append(_record)
            _stored = bool(_records) and all(r.get("status") == "verified" for r in _records.values())
        except Exception as error:  # noqa: BLE001 - alert fallback below
            progress(f"[archive] revisione atto {key} non archiviata: {error}")
        if _stored:
            _target.pop("source_revision_alert", None)
        else:
            _target["source_revision_alert"] = {
                "detected_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "changes": changes,
            }
        archive.save_registry(_reg)
        return _stored

    for notice in revalidation_due:
        if not _action_slot():
            progress("bounded stop: limite azioni raggiunto (ricontrolli)")
            break
        key = notice_key(notice)
        entry = registry["notices"].get(key) or {}
        by_url = {f.get("source_url"): f for f in entry.get("files", []) if f.get("source_url")}
        changed, fetch_failed = [], False
        doc_urls = notice_document_urls(notice)
        bodies = {}
        for url in doc_urls:
            try:
                bodies[url] = transport.fetch_bytes(url)
            except Exception as error:  # noqa: BLE001 - retry next run, keep alert unset
                fetch_failed = True
                bodies[url] = None
                progress(f"[archive] ricontrollo sorgente atto {key} fallito: {error}")
        _pages_cache = {}
        def _body_pages(url):
            if url not in _pages_cache:
                _pages_cache[url] = private_archive.pdf_page_fingerprints(bodies[url]) if bodies.get(url) else None
            return _pages_cache[url]
        _ced_pages = {}
        def _row_expected_pages(row):
            if row.get("page_sha256s"):
                return row["page_sha256s"]
            _name = Path(row["path"]).name
            if _name in _ced_pages:
                return _ced_pages[_name]
            _pages = None
            if archive.destinations:
                try:
                    _orig = archive._fetch_verified_bytes(archive.destinations[0], entry.get("package_path", ""), [{"path": _name, "sha256": row.get("sha256"), "size": row.get("size", 0)}]).get(_name, b"")
                    _pages = private_archive.pdf_page_fingerprints(_orig) if _orig else None
                except Exception:  # noqa: BLE001 - fall back to text/bytes
                    _pages = None
            _ced_pages[_name] = _pages
            if _pages:
                row["page_sha256s"] = _pages
            return _pages
        def _content_matches(row, url):
            """True/False = content-equal/changed, None = inconclusive."""
            body = bodies.get(url)
            if body is None:
                return None
            if str(row.get("path", "")).lower().endswith(".pdf"):
                if body[:4] != b"%PDF":
                    return None
                expected = _row_expected_pages(row)
                if expected:
                    actual_pages = _body_pages(url)
                    return None if actual_pages is None else actual_pages == expected
                if row.get("text_sha256"):
                    th = private_archive.pdf_text_fingerprint(body)
                    return None if th is None else th == row["text_sha256"]
                return hashlib.sha256(body).hexdigest() == row.get("sha256") and len(body) == row.get("size")
            return hashlib.sha256(body).hexdigest() == row.get("sha256") and len(body) == row.get("size")
        # Identity matching: exact URL first. A rotated URL matches a row
        # only when its content is proven identical (unique candidate);
        # position/count alone never equates attachments.
        matched = {}
        used_row_urls = set()
        for url in doc_urls:
            if url in by_url:
                matched[url] = by_url[url]
                used_row_urls.add(url)
        unmatched_rows = [f for u, f in by_url.items() if u not in used_row_urls]
        unmatched_urls = []
        for url in doc_urls:
            if url in matched:
                continue
            body = bodies.get(url)
            if body is None:
                continue
            if body[:4] != b"%PDF" and any(str(r.get("path", "")).lower().endswith(".pdf") for r in unmatched_rows):
                fetch_failed = True
                progress(f"[archive] ricontrollo sorgente atto {key} non conclusivo per {url}")
                continue
            candidates = [r for r in unmatched_rows if _content_matches(r, url) is True]
            if len(candidates) == 1:
                matched[url] = candidates[0]
                unmatched_rows.remove(candidates[0])
            else:
                unmatched_urls.append(url)
        for url in unmatched_urls:
            _change = {"source_url": url, "kind": "inventory_new",
                       "actual_sha256": hashlib.sha256(bodies[url]).hexdigest()}
            if len(unmatched_rows) == 1:
                _change["expected_sha256"] = unmatched_rows[0].get("sha256")
                _change["possible_predecessor_path"] = unmatched_rows[0].get("path")
            changed.append(_change)
        for row in unmatched_rows:
            changed.append({"source_url": row.get("source_url"), "kind": "inventory_missing",
                            "path": row.get("path"), "expected_sha256": row.get("sha256")})
        for url, row in matched.items():
            verdict = _content_matches(row, url)
            if verdict is None:
                fetch_failed = True
                progress(f"[archive] ricontrollo sorgente atto {key} non conclusivo per {url}")
                continue
            if verdict is False:
                changed.append({"source_url": url, "kind": "content",
                                "expected_sha256": row.get("sha256"),
                                "actual_sha256": hashlib.sha256(bodies[url]).hexdigest()})
        if fetch_failed and not changed:
            continue
        stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
        if changed:
            # Confirmed content revisions (all changes kind=content with
            # matched rows) are archived under revision-<n>/; inventory-only
            # or inconclusive changes stay alert-only for the operator.
            _rev_docs = []
            if all(c.get("kind") == "content" for c in changed):
                _rev_docs = [
                    {"source_url": _u, "filename": Path(_r["path"]).name, "content": bodies[_u]}
                    for _u, _r in matched.items() if bodies.get(_u) is not None
                ]
                if any(d["filename"].lower().endswith(".pdf") and d["content"][:4] != b"%PDF" for d in _rev_docs):
                    _rev_docs = []
            _stored = False
            if _rev_docs:
                registry["notices"][key] = entry
                archive.save_registry(registry)
                _stored = _store_revision(notice, _rev_docs, changed)
                registry = archive.load_registry()
            result["source_changed"] += 1
            if _rev_docs:
                # Helper already persisted revision record or alert from a
                # fresh load; saving the local snapshot would clobber it.
                progress(f"[archive] revisione sorgente atto {key} "
                         + ("archiviata, originale conservato" if _stored
                            else "ATTENZIONE cambiata, originale conservato"))
                continue
            entry["source_revision_alert"] = {"detected_at": stamp, "changes": changed}
            progress(f"[archive] ATTENZIONE sorgente cambiata atto {key}: "
                     "originale conservato, revisione da gestire")
        else:
            entry["content_checked_at"] = stamp
            entry.pop("source_revision_alert", None)
        registry["notices"][key] = entry
        archive.save_registry(registry)

    failures = {}
    done = 0
    total_bytes = 0
    for notice in refresh:
        if not _action_slot():
            progress("bounded stop: limite azioni raggiunto (refresh)")
            break
        key = notice_key(notice)
        try:
            archive.refresh_readme(notice, fingerprint(notice))
            result["readme_refreshed"] += 1
            progress(f"scheda aggiornata atto {key} (nessun PDF ricaricato)")
        except Exception as error:  # noqa: BLE001 - record and continue with the run
            failures[key] = str(error)
            progress(f"scheda atto {key} ERRORE {error}")
    for index, notice in enumerate(pending, start=1):
        if not _action_slot():
            progress("bounded stop: limite azioni raggiunto (stage)")
            break
        key = notice_key(notice)
        urls = notice_document_urls(notice)
        try:
            if urls:
                progress(f"{index}/{total} atto {key}: download di {len(urls)} file...")
                documents = [
                    {
                        "source_url": url,
                        "filename": document_filename(url),
                        "content": transport.fetch_bytes(url),
                    }
                    for url in urls
                ]
                progress(f"{index}/{total} atto {key}: download completato, invio a Dropbox e Drive...")
                # Combined change guard (M6): metadata AND bytes changed at
                # the same URL. Preserve the verified original: flag the new
                # revision instead of staging over it (same-size republication
                # in transfer would otherwise overwrite silently).
                _entry = (archive.load_registry()["notices"].get(key) or {})
                _by_url = {f.get("source_url"): f for f in _entry.get("files", []) if f.get("source_url")}
                def _doc_matches(_doc, _row):
                    if _row.get("page_sha256s"):
                        _pages = private_archive.pdf_page_fingerprints(_doc["content"])
                        if _pages is not None:
                            return _pages == _row["page_sha256s"]
                    if _row.get("text_sha256"):
                        _th = private_archive.pdf_text_fingerprint(_doc["content"])
                        if _th is not None:
                            return _th == _row["text_sha256"]
                    return hashlib.sha256(_doc["content"]).hexdigest() == _row.get("sha256")
                # Inventory + content detection on the stage path: URL or
                # inventory changes alter the notice fingerprint, so such
                # acts arrive here as pending instead of via revalidation.
                # Exact URL identity first; a rotated URL matches a missing
                # row only on proven content identity (unique candidate).
                _matched_rows = {}
                _used_urls = set()
                for _d in documents:
                    _r = _by_url.get(_d["source_url"])
                    if _r is not None:
                        _matched_rows[_d["source_url"]] = _r
                        _used_urls.add(_d["source_url"])
                _missing_rows = [f for u, f in _by_url.items() if u not in _used_urls]
                _changed = [
                    {"source_url": d["source_url"], "kind": "content",
                     "expected_sha256": _matched_rows[d["source_url"]].get("sha256"),
                     "actual_sha256": hashlib.sha256(d["content"]).hexdigest()}
                    for d in documents if d["source_url"] in _matched_rows
                    and not _doc_matches(d, _matched_rows[d["source_url"]])
                ]
                for _d in documents:
                    if _d["source_url"] in _matched_rows:
                        continue
                    _cands = [r for r in _missing_rows if _doc_matches(_d, r)]
                    if len(_cands) == 1:
                        _missing_rows.remove(_cands[0])
                    else:
                        _e = {"source_url": _d["source_url"], "kind": "inventory_new",
                              "actual_sha256": hashlib.sha256(_d["content"]).hexdigest()}
                        if len(_missing_rows) == 1:
                            _e["expected_sha256"] = _missing_rows[0].get("sha256")
                            _e["possible_predecessor_path"] = _missing_rows[0].get("path")
                        _changed.insert(0, _e)
                for _r in _missing_rows:
                    _changed.append({"source_url": _r.get("source_url"), "kind": "inventory_missing",
                                     "path": _r.get("path"), "expected_sha256": _r.get("sha256")})
                if _changed and any(v.get("status") == "verified" for v in (_entry.get("destinations") or {}).values()):
                    _rev_ok = all(
                        not d["filename"].lower().endswith(".pdf") or d["content"][:4] == b"%PDF"
                        for d in documents
                    )
                    _stored = _store_revision(notice, documents, _changed) if _rev_ok else False
                    result["source_changed"] += 1
                    if _stored:
                        progress(f"{index}/{total} atto {key}: revisione archiviata, originale conservato")
                    else:
                        progress(f"{index}/{total} atto {key}: ATTENZIONE sorgente cambiata, originale conservato")
                    done += 1
                    continue
            else:
                # No downloadable documents: still archive the act sheet
                # (README.md + _tecnico), like the Telegram message with links.
                documents = []
                progress(f"{index}/{total} atto {key}: senza documenti, creo solo la scheda...")
            outcome = archive.stage_notice(
                notice, fingerprint(notice), documents, progress=progress
            )
        except (OSError, RuntimeError, ValueError) as error:
            done += 1
            pct = (done * 100 // total) if total else 100
            failures[key] = str(error)
            progress(f"{index}/{total} {pct}% atto {key} ERRORE {error}")
            continue
        done += 1
        act_bytes = sum(len(doc["content"]) for doc in documents)
        total_bytes += act_bytes
        pct = (done * 100 // total) if total else 100
        state = "OK" if outcome["ok"] else "PARZIALE"
        names = ", ".join(doc["filename"] for doc in documents)
        elapsed = max(time.monotonic() - started, 0.001)
        progress(
            f"{index}/{total} {pct}% {state} atto {key} "
            f"{outcome['package_path']} file={len(documents)} byte={act_bytes} "
            f"totale_byte={total_bytes} velocita={total_bytes / elapsed / 1e6:.1f}MB/s [{names}]"
        )
        if outcome["ok"]:
            result["staged"] += 1
        else:
            failures[key] = {
                name: record["status"] for name, record in outcome["destinations"].items()
            }

    # Ced indexes (global + per-year markdown, machine JSON mirroring public/index.json).
    # Bounded runs (--archive-only-notice) must never rewrite the complete
    # indexes from their 1-notice subset (H1): skip the rewrite entirely.
    if only_ids:
        result["indexes"] = 0
        progress("indici Ced non aggiornati: run limitato a notice selezionate")
        progress(f"completato staged={result['staged']}/{total} byte={total_bytes}")
        if failures:
            result["archive_errors"] = len(failures)
        result["unresolved_revisions"] = _unresolved_revisions()
        result["outcome"] = archive_outcome(result)
        return result
    try:
        fresh = archive.load_registry()
        rows = private_archive.build_indexes(ordered, fresh)
        bodies = {
            f"{private_archive.PROJECT}/INDICE.md": private_archive.render_index_markdown(
                rows, "Albo Pretorio APT Basilicata - indice completo"
            ).encode(),
            f"{private_archive.PROJECT}/indice.json": (
                json.dumps({"notices": rows}, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
            ).encode(),
        }
        years = {}
        for row in rows:
            years.setdefault(str(row.get("year") or (fresh.get("notices",{}).get(str(row.get("id") or ""),{}).get("act_date","")[:4] or row.get("year") or "unknown")), []).append(row)
        for year, year_rows in years.items():
            bodies[f"{private_archive.PROJECT}/{year}/INDICE.md"] = private_archive.render_index_markdown(
                year_rows, f"Albo Pretorio APT Basilicata - {year}"
            ).encode()
        for destination in archive.destinations:
            for relative, body in bodies.items():
                target = archive.target_for(destination, relative)
                try:
                    if archive._cat(target) == body:
                        continue
                except Exception:
                    pass
                archive._rcat(target, body)
        result["indexes"] = len(bodies)
        progress(f"indici Ced aggiornati: {len(bodies)} file su {len(archive.destinations)} destinazioni")
    except Exception as error:  # noqa: BLE001
        failures["indexes"] = str(error)
        progress(f"indici Ced ERRORE {error}")

    progress(f"completato staged={result['staged']}/{total} byte={total_bytes}")

    if failures:
        result["archive_errors"] = len(failures)
    result["unresolved_revisions"] = _unresolved_revisions()
    result["outcome"] = archive_outcome(result)
    return result


def record_telegram_message(state, key, current, response, document_url=None):
    message_id = response.get("message_id") if isinstance(response, dict) else None
    if isinstance(message_id, bool) or not isinstance(message_id, int) or message_id < 1:
        raise RuntimeError("Telegram response is missing a valid message_id")
    deliveries = state["telegram_messages"].setdefault(key, [])
    if document_url:
        delivery = next(
            (item for item in reversed(deliveries) if item["fingerprint"] == current),
            None,
        )
        if delivery is None:
            delivery = {"fingerprint": current, "text_message_id": None, "documents": {}}
            deliveries.append(delivery)
        delivery["documents"][document_url] = message_id
    else:
        # A new text version starts a new delivery; earlier PDFs stay under the fingerprint
        # they were actually sent with.
        deliveries.append(
            {"fingerprint": current, "text_message_id": message_id, "documents": {}}
        )


def publish_message(transport, telegram_url, chat_id, text):
    response = transport.request(
        "POST", telegram_url, {"chat_id": chat_id, "text": text, "parse_mode": "HTML"}
    )
    if not response.get("ok"):
        raise RuntimeError(response.get("description") or "telegram error")
    return response["result"]


TELEGRAM_TEXT_LIMIT = 4096
TELEGRAM_CAPTION_LIMIT = 1024


def document_caption(notice):
    caption = f"PDF ufficiale: Atto {notice.get('number') or ''}/{notice.get('year') or ''}"
    if len(caption) > TELEGRAM_CAPTION_LIMIT:
        caption = caption[: TELEGRAM_CAPTION_LIMIT - 3] + "..."
    return caption


# Fields rendered as the visible part of the message; every other public field goes inside the quote.
MESSAGE_MAIN_FIELDS = (
    "published",
    "title",
    "category",
    "sector",
    "year",
    "number",
    "status",
    "expires",
    "cntResponsabileProcedimento",
    "cntDataDocumentoOrigine",
)
MESSAGE_VALUE_LIMIT = 500
MESSAGE_URL_LIMIT = 300
QUOTE_OPEN = "<blockquote expandable>"
QUOTE_CLOSE = "</blockquote>"


def _clip(text, size):
    if len(text) <= size:
        return text
    if size <= 3:
        return ""
    clipped = text[: size - 3] + "..."
    cut = clipped.rfind("&")
    if cut > clipped.rfind(";"):
        # An ampersand only comes from an escaped value, so it starts an entity that must stay whole.
        clipped = clipped[:cut] + "..."
    return clipped


def _esc(value, limit=MESSAGE_VALUE_LIMIT):
    text = "" if value is None else str(value)
    # Escaping first, then clipping keeps a long or hostile value from breaking the message bound.
    return _clip(html.escape(text, quote=True), limit)


def _link(url, label):
    safe = public_url(url)
    if not safe:
        return f"{label}: link non disponibile"
    return f'<a href="{_esc(safe, MESSAGE_URL_LIMIT)}">{label}</a>'


def _bounded(head, quote):
    def render(lines, body):
        parts = list(lines)
        if body:
            parts.append(f"{QUOTE_OPEN}{body}{QUOTE_CLOSE}")
        return "\n".join(parts)

    message = render(head, quote)
    if len(message) <= TELEGRAM_TEXT_LIMIT:
        return message
    # Whole lines keep every tag balanced, so a message that is still too long loses its last lines.
    overhead = len(QUOTE_OPEN) + len(QUOTE_CLOSE) + 1
    while len(head) > 1 and len(render(head, "")) + overhead > TELEGRAM_TEXT_LIMIT:
        head.pop()
    budget = TELEGRAM_TEXT_LIMIT - len(render(head, "")) - overhead
    return render(head, _clip(quote, budget))


def _is_expired(notice, today):
    if str(notice.get("status") or "").strip().upper() == "SCADUTO":
        return True
    try:
        return date.fromisoformat(str(today)) > date.fromisoformat(str(notice.get("expires")))
    except ValueError:
        return False


def _act_headline(notice, updated, archived, today):
    # Precedence is fixed: a changed act is updated, an expired one is expired before archived.
    if updated:
        return "Atto aggiornato APT Basilicata"
    if _is_expired(notice, today):
        return "Atto scaduto APT Basilicata"
    if archived:
        return "Atto archiviato APT Basilicata"
    return "Nuovo atto APT Basilicata"


def format_message(notice, detail_base, updated=False, archived=False, today=None):
    headline = _act_headline(notice, updated, archived, today)
    head = [
        f"<b>{headline}</b>",
        f"<u>Atto {_esc(notice.get('number'))}/{_esc(notice.get('year'))}</u>",
        "",
        "<b>Collegamenti</b>",
    ]
    detail_url = notice.get("detail_url") or build_detail_url(
        detail_base, notice.get("id") or ""
    )
    head.append(_link(detail_url, "Atto ufficiale"))
    if notice.get("document_url"):
        head.append(_link(notice["document_url"], "PDF ufficiale"))
    attachments = notice.get("attachment_urls") or []
    for index, url in enumerate(attachments, 1):
        label = f"Allegato {index}" if len(attachments) > 1 else "Allegato"
        head.append(_link(url, label))
    head.extend(["", "<b>Titolo</b>"])
    if notice.get("title"):
        head.append(_esc(notice["title"]))
    head.extend(["", "<b>Date e responsabile</b>"])
    if notice.get("published"):
        head.append(f"Pubblicato il: {_esc(_display_date(notice['published']))}")
    if notice.get("expires"):
        head.append(f"Scade il: {_esc(_display_date(notice['expires']))}")
    if notice.get("cntResponsabileProcedimento"):
        head.append(f"Responsabile: {_esc(notice['cntResponsabileProcedimento'])}")
    if notice.get("cntDataDocumentoOrigine"):
        head.append(f"Documento del: {_esc(_display_date(notice['cntDataDocumentoOrigine']))}")
    head.extend(["", "<b>Classificazione e stato</b>"])
    tags = [f"#{_hashtag(notice.get('category'))}", f"#{_hashtag(notice.get('sector'))}"]
    tags = [tag for tag in tags if len(tag) > 1]
    if tags:
        head.append(" ".join(_esc(tag) for tag in tags))
    if notice.get("status"):
        head.append(f"Stato: {_esc(notice['status'])}")
    head.append("")
    quote = [
        f"{_esc(label)}: {_esc(value)}" for label, value in _field_rows(notice, MESSAGE_MAIN_FIELDS)
    ]
    if not notice.get("expires"):
        quote.insert(0, "Scadenza: non nota")
    return _bounded(head, "\n".join(quote))


def multipart_body(fields, filename, content):
    boundary = f"aptcron{os.urandom(16).hex()}"
    filename = re.sub(r'[\\\r\n"]', "_", str(filename))
    head = b"".join(
        f'--{boundary}\r\nContent-Disposition: form-data; name="{_header_value(name)}"\r\n\r\n'
        f"{_header_value(value)}\r\n".encode("utf-8")
        for name, value in fields.items()
    )
    head += (
        f'--{boundary}\r\nContent-Disposition: form-data; name="document"; '
        f'filename="{_header_value(filename)}"\r\n'
        f"Content-Type: {mimetypes.guess_type(filename)[0] or 'application/octet-stream'}\r\n\r\n"
    ).encode("utf-8")
    # shortcut: the body is assembled in memory, so a 50 MB document peaks at roughly twice its size;
    # stream the parts only if the Telegram limit grows.
    return (
        head + content + f"\r\n--{boundary}--\r\n".encode("utf-8"),
        f"multipart/form-data; boundary={boundary}",
    )


class UrllibTransport:
    @staticmethod
    def _error_payload(error):
        try:
            payload = json.loads(error.read().decode("utf-8"))
        except (AttributeError, OSError, ValueError):
            return None
        return payload if isinstance(payload, dict) else None

    def _retry_rate_limit(self, url, error=None, payload=None, attempt=0):
        parts = urlsplit(url)
        if parts.scheme != "https" or parts.hostname != "api.telegram.org":
            return False
        if attempt + 1 >= TELEGRAM_RATE_LIMIT_ATTEMPTS:
            return False
        if error is not None and error.code != 429:
            return False
        if error is not None and payload is None:
            # A 429 body can carry parameters.retry_after even without a Retry-After header.
            payload = self._error_payload(error)
        if error is None and (
            not isinstance(payload, dict) or payload.get("error_code") != 429
        ):
            return False
        retry_after = None
        if isinstance(payload, dict) and payload.get("error_code") == 429:
            parameters = payload.get("parameters") or {}
            retry_after = parameters.get("retry_after") if isinstance(parameters, dict) else None
        if error is not None:
            headers = error.headers or {}
            retry_after = headers.get("Retry-After") or retry_after
            try:
                error.close()
            except AttributeError:
                pass
        try:
            delay = int(float(retry_after))
        except (TypeError, ValueError, OverflowError):
            delay = 1
        time.sleep(min(max(delay, 1) + attempt, TELEGRAM_RATE_LIMIT_MAX_DELAY))
        return True

    def _retry_transient_error(self, url, attempt):
        parts = urlsplit(url)
        if parts.scheme != "https" or parts.hostname != "api.telegram.org":
            return False
        if attempt + 1 >= TELEGRAM_RATE_LIMIT_ATTEMPTS:
            return False
        time.sleep(min(2**attempt, 8))
        return True

    def _request_json(self, request, timeout):
        attempt = 0
        while True:
            try:
                with urlopen(request, timeout=timeout) as response:
                    payload = json.loads(response.read().decode("utf-8"))
                if self._retry_rate_limit(request.full_url, payload=payload, attempt=attempt):
                    attempt += 1
                    continue
                return payload
            except HTTPError as error:
                if self._retry_rate_limit(request.full_url, error=error, attempt=attempt):
                    attempt += 1
                    continue
                raise
            except URLError:
                if self._retry_transient_error(request.full_url, attempt):
                    attempt += 1
                    continue
                raise

    def request(self, method, url, payload=None):
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        request = Request(
            url,
            data=data,
            headers={
                "Accept": "application/json",
                "Content-Type": "application/json",
                "User-Agent": USER_AGENT,
            },
            method=method,
        )
        return self._request_json(request, HTTP_TIMEOUT)

    def fetch_bytes(self, url):
        if not public_url(url):
            raise RuntimeError(f"refusing a non-http document URL: {url}")
        request = Request(url, headers={"Accept": "application/pdf", "User-Agent": USER_AGENT})
        with urlopen(request, timeout=HTTP_TIMEOUT) as response:
            # One byte past the bound is enough for publish_document to reject it.
            return response.read(DOCUMENT_MAX_BYTES + 1)

    def send_document(self, url, fields, filename, content):
        data, content_type = multipart_body(fields, filename, content)
        request = Request(
            url,
            data=data,
            headers={
                "Accept": "application/json",
                "Content-Type": content_type,
                "User-Agent": USER_AGENT,
            },
            method="POST",
        )
        return self._request_json(request, DOCUMENT_UPLOAD_TIMEOUT)


def parse_positive_int(value, name):
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        raise ValueError(f"{name} must be a positive integer") from None
    if parsed < 1:
        raise ValueError(f"{name} must be a positive integer")
    return parsed


def redact_credentials(text, token):
    message = str(text)
    return message.replace(token, "[REDACTED]") if token else message


TELEGRAM_PROFILES = {
    "production": ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID"),
    "test": ("APT_TEST_TELEGRAM_BOT_TOKEN", "APT_TEST_TELEGRAM_CHAT_ID"),
}
DETAIL_PATH_SUFFIX = "/dettaglio-pap"


def build_detail_url(base, notice_id):
    """The official register serves act details only under the dettaglio-pap path."""
    return f"{base.rstrip('/')}/{notice_id}{DETAIL_PATH_SUFFIX}"


def telegram_credentials(profile):
    """Read only the credential names belonging to the selected destination profile."""
    token_name, chat_name = TELEGRAM_PROFILES[profile]
    return os.environ.get(token_name, ""), os.environ.get(chat_name, "")


def load_env_file(path=None):
    """Load KEY=VALUE lines without overriding values already in the environment."""
    source = path or os.environ.get("APT_ENV_FILE") or Path(__file__).resolve().parent / ".env"
    env_path = Path(source)
    if not env_path.is_file():
        return
    for line in env_path.read_text(encoding="utf-8").splitlines():
        name, separator, value = line.strip().partition("=")
        if not separator or not name or name.startswith("#"):
            continue
        os.environ.setdefault(name.removeprefix("export ").strip(), value.strip().strip("'\""))


def main(argv=None):
    load_env_file()
    parser = argparse.ArgumentParser(description="Publish new APT Basilicata notices to Telegram")
    parser.add_argument("--dry-run", action="store_true", help="read the source without publishing or saving state")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--refresh-index",
        action="store_true",
        help="rebuild the public index without state or Telegram credentials",
    )
    mode.add_argument(
        "--backfill",
        action="store_true",
        help="publish the whole published archive oldest first, without rebuilding the index",
    )
    mode.add_argument(
        "--archive-private",
        action="store_true",
        help="copy the official documents into the private Dropbox and Drive remotes; sends nothing to Telegram",
    )
    mode.add_argument(
        "--archive-private-dry-run",
        action="store_true",
        help="report what the private archive would copy, without any transfer",
    )
    mode.add_argument(
        "--archive-ledger",
        action="store_true",
        help="print the unified per-notice delivery ledger (registry + telegram index) as JSON; local/private only",
    )
    mode.add_argument(
        "--archive-status",
        action="store_true",
        help="print sanitized aggregate delivery counts as JSON",
    )
    mode.add_argument(
        "--archive-doctor",
        action="store_true",
        help="read-only preflight: rclone, both remotes, conversion tools, registry (no transfers, no secrets printed)",
    )
    mode.add_argument(
        "--archive-state-status",
        action="store_true",
        help="print authoritative registry backend status as JSON",
    )
    mode.add_argument(
        "--archive-state-init",
        action="store_true",
        help="initialize the authoritative remote registry from the local registry file (fails if remote exists)",
    )
    mode.add_argument(
        "--archive-state-export",
        metavar="PATH",
        help="export the authoritative registry to a local PATH",
    )
    mode.add_argument(
        "--archive-state-restore",
        metavar="PATH",
        help="restore the authoritative registry from a local PATH (conditional)",
    )
    mode.add_argument(
        "--archive-verify",
        metavar="IDS",
        help="comma-separated notice ids to verify read-only against both destinations",
    )
    parser.add_argument(
        "--source-url",
        default=os.environ.get("APT_SOURCE_URL", "https://siopi.publisys.it/kapi-aptbasilicata/api/pap/filter"),
    )
    parser.add_argument("--state-path", default=os.environ.get("APT_STATE_PATH", "state/notices.json"))
    parser.add_argument(
        "--attachments-base",
        default=os.environ.get(
            "APT_ATTACHMENTS_BASE",
            "https://siopi.publisys.it/kapi-aptbasilicata/api/pap/files",
        ),
    )
    parser.add_argument(
        "--index-dir",
        default=os.environ.get("APT_INDEX_DIR", "public"),
    )
    parser.add_argument(
        "--archive-only-notice",
        action="append",
        default=[],
        metavar="ID",
        help="restrict --archive-private to this notice id (repeatable; comma-separated allowed)",
    )
    args = parser.parse_args(argv)

    profile = os.environ.get("APT_TELEGRAM_PROFILE", "production").strip().lower() or "production"
    if profile not in TELEGRAM_PROFILES:
        parser.error(f"APT_TELEGRAM_PROFILE must be one of: {', '.join(TELEGRAM_PROFILES)}")
    token_name, chat_name = TELEGRAM_PROFILES[profile]
    token, chat_id = telegram_credentials(profile)
    archive_private = args.archive_private or args.archive_private_dry_run
    archive_report = args.archive_ledger or args.archive_status
    state_mode = bool(
        args.archive_state_status
        or args.archive_state_init
        or args.archive_state_export
        or args.archive_state_restore
    )
    if not (
        args.dry_run
        or args.refresh_index
        or archive_private
        or archive_report
        or args.archive_doctor
        or state_mode
        or args.archive_verify
    ) and (not token or not chat_id):
        parser.error(
            f"{token_name} and {chat_name} are required when APT_TELEGRAM_PROFILE={profile}, "
            "unless --dry-run or --refresh-index is used"
        )

    try:
        page_size = parse_positive_int(os.environ.get("APT_PAGE_SIZE", "20"), "APT_PAGE_SIZE")
    except ValueError as error:
        parser.error(str(error))

    config = {
        "source_url": args.source_url,
        "state_path": args.state_path,
        "today": date.today().isoformat(),
        "nature_id": os.environ.get("APT_NATURE_ID", "200152"),
        "size": page_size,
        "detail_base": os.environ.get(
            "APT_DETAIL_BASE",
            "https://siopi.publisys.it/sito-aptbasilicata/albo-pretorio/dettaglio",
        ),
        "attachments_base": args.attachments_base,
        "index_dir": args.index_dir,
        "telegram_url": f"https://api.telegram.org/bot{token}/sendMessage",
        "document_base": f"https://api.telegram.org/bot{token}/sendDocument",
        "chat_id": chat_id,
        "telegram_profile": profile,
        "dry_run": args.dry_run,
        "archive": args.backfill or archive_private,
        "archive_registry_path": os.environ.get(
            "APT_ARCHIVE_REGISTRY_PATH", "state/archive-registry.json"
        ),
        "archive_lock_path": os.environ.get("APT_ARCHIVE_LOCK_PATH", ""),
        "archive_only_notice_ids": {
            part.strip() for item in args.archive_only_notice for part in str(item).split(",") if part.strip()
        },
    }
    try:
        if state_mode:
            import private_archive as _pa

            _backend = _pa.make_registry_backend(Path(config["archive_registry_path"]))
            if args.archive_state_status:
                stats = _pa.state_status(_backend)
            elif args.archive_state_init:
                stats = _pa.state_init(_backend, Path(config["archive_registry_path"]))
            elif args.archive_state_export:
                stats = _pa.state_export(_backend, args.archive_state_export)
            else:
                stats = _pa.state_restore(_backend, args.archive_state_restore)
        elif args.archive_verify:
            import private_archive as _pa

            _reg = Path(config["archive_registry_path"])
            _arch = _pa.PrivateArchive(
                _reg,
                Path(config["archive_lock_path"] or f"{_reg}.lock"),
                private_archive_destinations(),
            )
            _ids = [p.strip() for p in str(args.archive_verify).split(",") if p.strip()]
            _reports = [_arch.verify_notice(i) for i in _ids]
            stats = {
                "verify": _reports,
                "outcome": "PARTIAL" if any(r.get("status") != "ok" for r in _reports) else "SUCCESS",
            }
        elif archive_report:
            import private_archive as _pa
            _reg_path = Path(config["archive_registry_path"])
            _registry = json.loads(_reg_path.read_text(encoding="utf-8")) if _reg_path.exists() else {"notices": {}}
            _tg_path = Path(config["index_dir"]) / "telegram-index.json"
            _tg_index = json.loads(_tg_path.read_text(encoding="utf-8")) if _tg_path.exists() else {"notices": {}}
            _ledger = _pa.build_delivery_ledger(_registry, _tg_index)
            stats = _ledger if args.archive_ledger else _pa.delivery_status_counts(_ledger)
        elif args.archive_doctor:
            stats = run_archive_doctor(config)
        elif args.refresh_index:
            stats = refresh_index(UrllibTransport(), config)
        elif archive_private:
            stats = run_private_archive(
                UrllibTransport(), config, dry_run=args.archive_private_dry_run
            )
        else:
            stats = run_once(UrllibTransport(), config)
    except Exception as error:
        print(f"error: {redact_credentials(error, token)}", file=sys.stderr)
        return 1
    print(json.dumps(stats, sort_keys=True))
    if isinstance(stats, dict) and stats.get("outcome") == "FAILED":
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
