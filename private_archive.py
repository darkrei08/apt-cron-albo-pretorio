"""Private archive transfer: in-memory bytes to Dropbox/Drive via `rclone rcat`.

Implements ADR 0017 (durable registry) and ADR 0018 (no disk staging).
"""

import contextlib
import fcntl
import hashlib
import json
import os
import re
import subprocess
import tempfile
import threading
import unicodedata
from datetime import date, datetime, timezone
from pathlib import Path

RCLONE_TIMEOUT = 600
DOCUMENT_MAX_BYTES = 50 * 1024 * 1024
COMPLETION_MARKER = "_tecnico/.archive-complete.json"
PROJECT = "Albo_Pretorio"
META_DIR = "_tecnico"
INDEX_FILE = "index.json"
MANIFEST_FILE = "manifest.json"


def _sha256(content):
    return hashlib.sha256(content).hexdigest()


def _readme_canonical_sha256(text):
    """Sheet digest ignoring the README.pdf size line.

    The sheet lists README.pdf's own size, but README.pdf is re-rendered
    from the sheet afterwards (and its bytes are not fully deterministic),
    so that one number can never match a rebuild. Masking it keeps the
    format-change check meaningful for every other line.
    """
    masked = re.sub(r"(?m)^- README\.pdf \(\d+ byte\)$", "- README.pdf (X byte)", text or "")
    return _sha256(masked.encode())


def _dropbox_content_hash(content):
    """Dropbox content hash: SHA-256 of concatenated SHA-256 digests of 4 MiB blocks."""
    blocks = [content[i:i + 4 * 1024 * 1024] for i in range(0, len(content), 4 * 1024 * 1024)] or [b""]
    return hashlib.sha256(b"".join(hashlib.sha256(block).digest() for block in blocks)).hexdigest()


# Native hashes rclone exposes per remote type (ARC-PERF probe 2026-12-11):
# Drive reports sha256/md5/sha1, Dropbox only its own content hash. Any other
# remote falls back to full `rclone cat` readback.
_NATIVE_HASH = {"drive": "sha256", "dropbox": "dropbox"}


def _ascii(value):
    return unicodedata.normalize("NFKD", str(value or "")).encode("ascii", "ignore").decode("ascii")


def _safe_component(value, fallback):
    """One path segment: no separators, no dot-dot, no spaces."""
    text = re.sub(r"[^A-Za-z0-9]+", "_", _ascii(value)).strip("_")
    return text or fallback


def _safe_filename(value):
    """Keep one extension so a backend can still infer the content type."""
    stem, dot, suffix = _ascii(value).rpartition(".")
    if not dot:
        return _safe_component(value, "document")
    return f"{_safe_component(stem, 'document')}.{_safe_component(suffix, 'bin')}"


def _iso_day(value):
    """Extract YYYY-MM-DD from the source date fields; empty when unknown."""
    if not value:
        return ""
    text = str(value).strip()
    for candidate in (text, text[:10]):
        try:
            return date.fromisoformat(candidate).isoformat()
        except ValueError:
            continue
    match = re.search(r"(\d{4})-(\d{2})-(\d{2})", text)
    if match:
        try:
            return date(
                int(match.group(1)), int(match.group(2)), int(match.group(3))
            ).isoformat()
        except ValueError:
            return ""
    match = re.search(r"(\d{2})/(\d{2})/(\d{4})", text)
    if match:
        try:
            return date(
                int(match.group(3)), int(match.group(2)), int(match.group(1))
            ).isoformat()
        except ValueError:
            return ""
    return ""


def _notice_day(notice):
    """Act date first (cntDataNumeroPap), then publication date."""
    for field in ("cntDataNumeroPap", "published"):
        day = _iso_day(notice.get(field))
        if day:
            return day
    return ""


def _notice_year(notice, day):
    if day:
        return day[:4]
    return _safe_component(notice.get("year"), "unknown-year")


def _notice_number(value):
    text = _safe_component(value, "")
    return text.lstrip("0") or "0" if text.isdigit() else text


def _folder_excerpt(value, limit):
    """Readable folder suffix: words joined by _, clipped at a word boundary."""
    text = _safe_component(value, "")
    if len(text) <= limit:
        return text
    clipped = text[:limit].rstrip("_")
    cut = clipped.rfind("_")
    return clipped[:cut] if cut > limit // 3 else clipped


def act_folder_name(notice, day, number):
    """`<date>_<number>[__<RESPONSABILE>][__<Titolo_breve>]`, e.g.
    2026-11-25_244__LAURINO_ROBERTA__Impegno_di_spesa_per_gestione

    Responsible and title excerpt are omitted when missing (never invented),
    so old acts without those fields keep the short date_number name.
    Total length stays <= 110 chars so every cloud backend accepts it.
    """
    base = f"{day}_{number}" if day and number else (number or day or "unknown")
    responsible = _folder_excerpt(notice.get("cntResponsabileProcedimento"), 30)
    excerpt = _folder_excerpt(notice.get("title"), 45)
    parts = [base]
    if responsible:
        parts.append(responsible.upper())
    if excerpt:
        parts.append(excerpt)
    folder = "__".join(parts)
    return folder[:110].rstrip("_")


class AccessError(RuntimeError):
    """Listing or read failure: the remote state is unknown, so nothing may be written."""


class UploadError(RuntimeError):
    """A write failed; the file stays pending and the next run retries it."""


def pdf_text_fingerprint(body):
    """SHA256 of whitespace-normalized extracted text, or None.

    The source endpoint regenerates PDFs per download (bytes differ on
    every fetch), so byte identity cannot detect content changes. Text
    identity can, for born-digital PDFs. Scanned PDFs yield no text layer
    and return None, falling back to byte comparison.
    """
    try:
        import fitz
    except Exception:  # noqa: BLE001 - PyMuPDF is a hard dep in the image
        return None
    try:
        doc = fitz.open(stream=body, filetype="pdf")
        try:
            text = "\n".join(page.get_text("text") for page in doc)
        finally:
            doc.close()
    except Exception:  # noqa: BLE001 - unparseable body: inconclusive
        return None
    normalized = " ".join(text.split())
    if not normalized:
        return None
    return _sha256(normalized.encode("utf-8"))


def pdf_page_fingerprints(body):
    """Per-page identity: SHA256 of (normalized text + 72dpi RGB render).

    Deterministic across per-download PDF regeneration (verified on the
    live endpoint: byte SHA differs every fetch, page renders identical).
    Distinguishes scanned-image, stamp and layout changes that share the
    same extracted text. None when unparseable or fitz is unavailable.
    """
    try:
        import fitz
    except Exception:  # noqa: BLE001
        return None
    try:
        doc = fitz.open(stream=body, filetype="pdf")
    except Exception:  # noqa: BLE001
        return None
    try:
        pages = []
        for page in doc:
            text = " ".join(page.get_text("text").split())
            pix = page.get_pixmap(matrix=fitz.Matrix(1, 1))
            pages.append(_sha256(f"{text}|{_sha256(pix.samples)}".encode("utf-8")))
        return pages or None
    except Exception:  # noqa: BLE001
        return None
    finally:
        doc.close()


def build_manifest(notice, fingerprint, documents, package_path_override=None):
    """Human folder for the act plus one inventory row per document.

    Human path (what people browse):
      Albo_Pretorio/<YYYY>/<YYYY-MM-DD>_<number>
    e.g. Albo_Pretorio/2026/2026-11-25_0257
    PDFs sit directly in that folder. Technical data (notice id, per-file
    SHA-256, manifest digest, marker) lives in the sorted-last _tecnico/
    subfolder of the same act folder, so browsing stays clean.
    """
    used = {}
    files = []
    contents = {}
    for index, document in enumerate(documents):
        content = document["content"]
        if len(content) > DOCUMENT_MAX_BYTES:
            raise ValueError(
                f"document exceeds {DOCUMENT_MAX_BYTES} bytes: {document.get('source_url')}"
            )
        name = _safe_filename(document.get("filename"))
        # Case-insensitive dedup: Dropbox/Drive folders collide on case.
        seen = used.get(name.lower(), 0)
        used[name.lower()] = seen + 1
        if seen:
            candidate = f"{index + 1}-{name}"
            suffix = 2
            while candidate.lower() in used:
                candidate = f"{index + 1}-{suffix}-{name}"
                suffix += 1
            name = candidate
            used[name.lower()] = 1
        path = name
        row = {
            "path": path,
            "source_url": document.get("source_url"),
            "sha256": _sha256(content),
            "size": len(content),
        }
        if path.lower().endswith(".pdf"):
            text_hash = pdf_text_fingerprint(content)
            if text_hash:
                row["text_sha256"] = text_hash
            page_hashes = pdf_page_fingerprints(content)
            if page_hashes:
                row["page_sha256s"] = page_hashes
        files.append(row)
        contents[path] = content

    day = _notice_day(notice)
    year = _notice_year(notice, day)
    number = _notice_number(notice.get("number"))
    act_folder = act_folder_name(notice, day, number)
    package_path = package_path_override or "/".join(
        [
            PROJECT,
            year,
            act_folder,
        ]
    )
    source_fingerprint = conversion_fingerprint_for(files)
    readme_text = build_readme(notice, {
        "act_date": day, "act_year": year, "act_number": number, "files": files,
        "package_path": package_path,
    })
    conversion = _convert_act(readme_text, contents)
    if conversion["files"]:
        # Rebuild the sheet listing the converted outputs too, then
        # re-render README.pdf from that final text so .md and .pdf agree.
        full_files = files + conversion["files"]
        readme_text = build_readme(notice, {
            "act_date": day, "act_year": year, "act_number": number,
            "files": full_files, "package_path": package_path,
        })
        if "README.pdf" in conversion["contents"]:
            pdf_body = _render_readme_pdf(readme_text)
            if pdf_body is not None:
                conversion["contents"]["README.pdf"] = pdf_body
                for entry in conversion["files"]:
                    if entry["path"] == "README.pdf":
                        entry["sha256"] = _sha256(pdf_body)
                        entry["size"] = len(pdf_body)
            else:
                conversion["contents"].pop("README.pdf", None)
                conversion["files"] = [f for f in conversion["files"] if f["path"] != "README.pdf"]
                conversion["notes"].append("README.pdf:re-render-failed")
                readme_text = build_readme(notice, {
                    "act_date": day, "act_year": year, "act_number": number,
                    "files": files + conversion["files"], "package_path": package_path,
                })
    files = files + conversion["files"]
    contents.update(conversion["contents"])
    inventory = json.dumps(
        [[file["path"], file["sha256"], file["size"]] for file in files],
        sort_keys=True, separators=(",", ":"),
    )
    return {
        "manifest_digest": _sha256(inventory.encode()),
        "readme_pdf_sha256": _sha256(conversion["contents"]["README.pdf"]) if "README.pdf" in conversion["contents"] else None,
        "package_path": package_path,
        "act_date": day,
        "act_year": year,
        "act_number": number,
        "notice_id": str(notice.get("id") or ""),
        "notice_fingerprint": fingerprint,
        "files": files,
        "contents": contents,
        "readme": readme_text,
        "conversion_notes": conversion["notes"],
        "conversion_fingerprint": source_fingerprint,
        "conversion_contents": conversion["contents"],
    }


def _display_date(value):
    """Telegram date format: DD/MM/YYYY when ISO, raw value otherwise."""
    if not value:
        return ""
    try:
        return date.fromisoformat(str(value)).strftime("%d/%m/%Y")
    except ValueError:
        return str(value)


def _hashtag(value):
    return _safe_component(value, "") if _safe_component(value, "") else ""


# Same fields Telegram shows first in the message head; the rest go to Dettagli.
README_MAIN_FIELDS = (
    "published", "title", "category", "sector", "year", "number",
    "status", "expires", "cntResponsabileProcedimento", "cntDataDocumentoOrigine",
)

# Italian labels for the quote-style detail rows (mirror apt_cron.FIELD_LABELS).
README_FIELD_LABELS = {
    "id": "ID", "title": "Titolo", "category": "Categoria", "sector": "Settore",
    "published": "Pubblicato il", "expires": "Scade il", "year": "Anno",
    "number": "Numero", "status": "Stato", "otypeId": "Tipo oggetto",
    "rootId": "Oggetto radice", "rootOtypeid": "Tipo oggetto radice",
    "cntAutoritaMittente": "Autorita mittente", "cntAnnoNumeroRpap": "Anno RPAP",
    "cntDataAnnullamento": "Data annullamento", "cntDataAnnullamentoTime": "Ora annullamento",
    "cntDataDocumentoOrigine": "Data documento di origine", "cntDataNumeroPap": "Data numero PAP",
    "cntDataNumeroPapTime": "Ora numero PAP", "cntDataNumeroRpap": "Data numero RPAP",
    "cntDataNumeroRpapTime": "Ora numero RPAP", "cntDataRigetto": "Data rigetto",
    "cntDataRigettoTime": "Ora rigetto", "cntDate": "Date",
    "cntDocumentoOrigine": "Documento di origine", "cntDurataPubblicazione": "Durata pubblicazione",
    "cntExternalId": "ID esterno", "cntExternalOggetto": "Oggetto esterno",
    "cntExternalSource": "Fonte esterna", "cntExternalStatus": "Stato esterno",
    "cntNaturaAtto": "Natura atto", "cntNoteAnnullamento": "Note annullamento",
    "cntNoteRigetto": "Note rigetto", "cntNumeri": "Numeri",
    "cntNumeroDocumentoOrigine": "Numero documento di origine", "cntNumeroGara": "Numero gara",
    "cntNumeroRpap": "Numero RPAP", "cntParentObjectId": "Oggetto padre",
    "cntParentOtypeId": "Tipo oggetto padre", "cntProponente": "Proponente",
    "cntResponsabileProcedimento": "Responsabile",
    "cntSettoreProponente": "Codice settore proponente",
}


def build_readme(notice, manifest):
    """README.md mirroring the Telegram message: same sections, order and values.

    Sections: Collegamenti, Titolo, Date e responsabile,
    Classificazione e stato, Dettagli, then the local copies inventory.
    Dates are formatted DD/MM/YYYY like Telegram (`_display_date`).
    Missing fields are omitted, never invented; missing expiry is explicit.
    """
    number = manifest.get("act_number") or _notice_number(notice.get("number"))
    year = manifest.get("act_year") or str(notice.get("year") or "")
    title = str(notice.get("title") or "").strip()
    lines = [f"# Atto {number}/{year}".rstrip("/ "), "", "## Collegamenti", ""]
    detail = notice.get("detail_url")
    lines.append(f"- [Atto ufficiale]({detail})" if detail else "- Atto ufficiale: link non disponibile")
    doc_url = notice.get("document_url")
    if doc_url:
        lines.append(f"- [PDF ufficiale]({doc_url})")
    attachments = [u for u in (notice.get("attachment_urls") or []) if u]
    for index, url in enumerate(attachments, 1):
        label = f"Allegato {index}" if len(attachments) > 1 else "Allegato"
        lines.append(f"- [{label}]({url})")
    lines += ["", "## Titolo", ""]
    if title:
        lines += [title, ""]
    lines += ["## Date e responsabile", ""]
    # One field per paragraph: consecutive bare lines merge into a single
    # paragraph when rendered (README.pdf would fuse them into one line).
    date_lines = []
    if notice.get("published"):
        date_lines.append(f"Pubblicato il: {_display_date(notice['published'])}")
    if notice.get("expires"):
        date_lines.append(f"Scade il: {_display_date(notice['expires'])}")
    if notice.get("cntResponsabileProcedimento"):
        date_lines.append(f"Responsabile: {notice['cntResponsabileProcedimento']}")
    if notice.get("cntDataDocumentoOrigine"):
        date_lines.append(f"Documento del: {_display_date(notice['cntDataDocumentoOrigine'])}")
    for j, dl in enumerate(date_lines):
        if j:
            lines.append("")
        lines.append(dl)
    lines += ["", "## Classificazione e stato", ""]
    tags = [f"#{_hashtag(notice.get('category'))}", f"#{_hashtag(notice.get('sector'))}"]
    tags = [tag for tag in tags if len(tag) > 1]
    if tags:
        lines.append(" ".join(tags))
    if notice.get("status"):
        if tags:
            lines.append("")
        lines.append(f"Stato: {notice['status']}")
    lines += ["", "## Dettagli", ""]
    if not notice.get("expires"):
        lines.append("Scadenza: non nota")
    for name, label in README_FIELD_LABELS.items():
        if name in README_MAIN_FIELDS:
            continue
        value = notice.get(name)
        if value not in (None, ""):
            lines.append(f"- {label}: {value}")
    files = manifest.get("files") or []
    lines += ["", "## Documenti salvati", ""]
    if files:
        for f in files:
            lines.append(f"- {f['path']} ({f['size']} byte)")
    else:
        lines.append("Atto senza documenti scaricabili dalla fonte: questa scheda riporta titolo e collegamenti ufficiali, come il messaggio Telegram.")
    if manifest.get("package_path") or manifest.get("act_date"):
        lines += ["", "---",
                  f"Cartella: {manifest.get('package_path', '')} · Data atto: {manifest.get('act_date', '')}"]
    return "\n".join(lines) + "\n"




_WRITER_LOCKS = {}
_WRITER_LOCKS_GUARD = threading.Lock()


@contextlib.contextmanager
def single_writer(lock_path):
    """Local single-writer guard. Cross-client locking is out of scope (ADR 0018).

    Reentrant within one process: nested acquisition (whole-run lock in
    apt_cron wrapping stage/refresh locks) increments a depth counter
    instead of flocking again, which would fail against itself.
    """
    lock_path = Path(lock_path)
    key = str(lock_path.resolve())
    with _WRITER_LOCKS_GUARD:
        held = _WRITER_LOCKS.get(key)
        if held is not None:
            held[1] += 1
            acquired = False
        else:
            lock_path.parent.mkdir(parents=True, exist_ok=True)
            handle = open(lock_path, "a+")
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                handle.close()
                raise RuntimeError(f"another archive process holds {lock_path}") from None
            _WRITER_LOCKS[key] = [handle, 1]
            acquired = True
    try:
        yield
    finally:
        with _WRITER_LOCKS_GUARD:
            held = _WRITER_LOCKS.get(key)
            if held is not None:
                held[1] -= 1
                if held[1] <= 0:
                    handle = held[0]
                    del _WRITER_LOCKS[key]
                    handle.close()


def _text(value):
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    return str(value or "")


def _absent(stderr):
    lowered = stderr.lower()
    return "not found" in lowered or "does not exist" in lowered


_CONVERT_CACHE = {}


def _load_convert():
    """tools/convert.py without a package import; None when unavailable."""
    if "module" in _CONVERT_CACHE:
        return _CONVERT_CACHE["module"]
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "_apt_convert", Path(__file__).with_name("tools") / "convert.py")
    if spec is None or spec.loader is None:
        return None
    module = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(module)
    except Exception:
        return None
    _CONVERT_CACHE["module"] = module
    return module


def conversion_fingerprint_for(files):
    """Fingerprint over source (path, sha256) rows, or None when unknowable.

    None (converter unavailable, or a row without sha256) means "never
    skip": callers must regenerate rather than trust a partial identity.
    Converted side files are excluded by the caller filtering sources.
    """
    convert = _load_convert()
    if convert is None or not files or any(not f.get("sha256") for f in files):
        return None
    return convert.conversion_fingerprint_for_sources(
        [(Path(f["path"]).name, f["sha256"]) for f in files]
    )


def _conversion_failed(notes):
    """True when a conversion attempt failed (retryable, never cacheable).

    Collisions (a source file owns the generated name) and layout
    warnings are permanent/expected outcomes, not failures.
    """
    for note in notes or []:
        text = str(note)
        if text.startswith("layout-warning:") or text.endswith(":collision") or text.endswith(":collision-source"):
            continue
        return True
    return False


def _convert_act(readme_text, contents):
    """README.pdf + `<stem>.md` per PDF attachment.

    Conversion itself uses a TemporaryDirectory scratch (deleted on return,
    see ADR 0018 conversion amendment); the transfer path stays in-memory.

    Only real `%PDF` bytes convert; anything else is skipped (raw bytes are
    still archived by the caller). This is best-effort side output: on ANY
    failure the raw package is unchanged and conversion issues are listed
    under ``notes`` for the manifest, never raised.
    """
    files, out, notes = [], {}, []
    convert = _load_convert()
    if convert is None:
        return {"files": files, "contents": out, "notes": ["convert-unavailable"]}
    os.environ.setdefault("SOURCE_DATE_EPOCH", "0")
    source_paths = set(contents)
    source_lower = {p.lower() for p in source_paths}
    with tempfile.TemporaryDirectory() as directory:
        base = Path(directory)
        md = base / "README.md"
        md.write_text(readme_text, encoding="utf-8")
        pdf = base / "README.pdf"
        if "readme.pdf" in source_lower:
            # A source attachment already owns this name: never overwrite it.
            notes.append("README.pdf:collision-source")
        else:
            try:
                convert.md_to_pdf(md, pdf)
                body = pdf.read_bytes()
                if body[:4] == b"%PDF":
                    out["README.pdf"] = _deterministic_pdf(body)
                else:
                    notes.append("README.pdf:bad-header")
            except Exception as error:  # noqa: BLE001 - best-effort side output
                notes.append(f"README.pdf:{error}")
        for path, content in list(contents.items()):
            if not path.lower().endswith(".pdf") or content[:4] != b"%PDF":
                continue
            target_md = Path(path).stem + ".md"
            if (Path(path).stem.lower() == "readme" or target_md.lower() in {k.lower() for k in out}
                    or target_md.lower() in source_lower):
                notes.append(f"{target_md}:collision")
                continue
            src = base / path
            dst = base / (Path(path).stem + ".md")
            try:
                src.write_bytes(content)
                info = convert.pdf_to_markdown(src, dst)
                for warning in (info or {}).get("layout_warnings", []):
                    notes.append(f"layout-warning:{Path(path).stem}: {warning}")
                body = dst.read_bytes()
                out[Path(path).stem + ".md"] = body
            except Exception as error:  # noqa: BLE001
                notes.append(f"{target_md}:{error}")
    for path in sorted(out):
        body = out[path]
        files.append({"path": path, "source_url": None,
                      "sha256": _sha256(body), "size": len(body)})
    return {"files": files, "contents": out, "notes": notes}


def _deterministic_pdf(body):
    """Strip volatile PDF metadata dates so converted bytes are reproducible."""
    import re as _re
    body = _re.sub(rb"/CreationDate\s*\([^)]*\)", b"/CreationDate (D:19700101000000Z)", body)
    body = _re.sub(rb"/ModDate\s*\([^)]*\)", b"/ModDate (D:19700101000000Z)", body)
    return body


def _render_readme_pdf(readme_text):
    """README sheet text -> deterministic PDF bytes, or None on any failure."""
    convert = _load_convert()
    if convert is None:
        return None
    os.environ.setdefault("SOURCE_DATE_EPOCH", "0")
    with tempfile.TemporaryDirectory() as directory:
        base = Path(directory)
        md = base / "README.md"
        pdf = base / "README.pdf"
        md.write_text(readme_text, encoding="utf-8")
        try:
            convert.md_to_pdf(md, pdf)
        except Exception:  # noqa: BLE001 - best-effort side output
            return None
        body = pdf.read_bytes() if pdf.exists() else b""
        return _deterministic_pdf(body) if body[:4] == b"%PDF" else None


class RegistryStateError(RuntimeError):
    """Authoritative registry state cannot be loaded/saved safely."""


class RegistryMissingError(RegistryStateError):
    """No authoritative registry exists where one is required."""


class RegistryConflictError(RegistryStateError):
    """Remote registry changed under us; refusing blind overwrite."""


class RegistryAuthError(RegistryStateError):
    """State backend credentials missing/expired without a refresh path."""


def _registry_digest(registry):
    # Digest covers version+generation+notices only: updated_at/run_id/
    # digest itself are excluded, so the field is never self-referential.
    payload = {
        "version": registry.get("version", 1),
        "generation": int(registry.get("generation", 0) or 0),
        "notices": registry.get("notices", {}),
    }
    return _sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode())


def _stamp_registry(registry, generation, run_id=None):
    registry["version"] = registry.get("version", 1)
    registry["generation"] = int(generation)
    registry["updated_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    if run_id:
        registry["run_id"] = run_id
    registry["digest"] = _registry_digest(registry)
    return registry


def _validate_registry(raw, source):
    try:
        registry = json.loads(raw.decode("utf-8") if isinstance(raw, (bytes, bytearray)) else raw)
    except Exception as error:
        raise RegistryStateError(f"malformed registry from {source}: {error}") from error
    if not isinstance(registry, dict) or not isinstance(registry.get("notices"), dict):
        raise RegistryStateError(f"malformed registry from {source}: missing notices")
    registry.setdefault("version", 1)
    registry.setdefault("generation", 0)
    if registry.get("digest") and registry["digest"] != _registry_digest(registry):
        raise RegistryStateError(f"registry digest mismatch from {source}")
    return registry


def _registry_bytes(registry):
    return (json.dumps(registry, sort_keys=True, indent=2) + "\n").encode()


class LocalRegistryBackend:
    """Existing atomic local JSON file (tempfile+fsync+replace+dir fsync)."""

    kind = "local"

    def __init__(self, path):
        self.path = Path(path)
        self.rev = None
        self._loaded_digest = None

    def load(self):
        if not self.path.exists():
            self.rev = 0
            self._loaded_digest = None
            return {"version": 1, "notices": {}}, self.rev
        registry = _validate_registry(self.path.read_bytes(), str(self.path))
        self.rev = int(registry.get("generation", 0) or 0)
        self._loaded_digest = registry.get("digest")
        return registry, self.rev

    def _disk_generation(self):
        try:
            current = json.loads(self.path.read_text(encoding="utf-8"))
            return int(current.get("generation", 0) or 0)
        except Exception:
            return 0

    def save(self, registry):
        # Local CAS: if the file digest changed since our load, another
        # writer moved the registry; refuse to overwrite their updates.
        # (The run lock serializes normal flows; this guards CLI one-shots
        # and same-process stale instances.)
        if self._loaded_digest is not None and self.path.exists():
            disk = _validate_registry(self.path.read_bytes(), str(self.path))
            if disk.get("digest") != self._loaded_digest:
                raise RegistryConflictError(
                    "local registry changed since load (stale writer); refusing overwrite"
                )
        generation = max(int(registry.get("generation", 0) or 0), self._disk_generation()) + 1
        _stamp_registry(registry, generation)
        payload = _registry_bytes(registry)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        handle = tempfile.NamedTemporaryFile("wb", dir=self.path.parent, delete=False)
        try:
            with handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(handle.name, self.path)
            _dir_fd = os.open(self.path.parent, os.O_DIRECTORY)
            try:
                os.fsync(_dir_fd)
            finally:
                os.close(_dir_fd)
        except Exception:
            Path(handle.name).unlink(missing_ok=True)
            raise
        self.rev = generation
        self._loaded_digest = registry.get("digest")
        return generation

    def health(self):
        registry, rev = self.load()
        return {
            "backend": self.kind,
            "generation": rev,
            "digest": _registry_digest(registry),
            "notices": len(registry.get("notices", {})),
            "updated_at": registry.get("updated_at"),
        }

    def initialize(self, registry):
        return self.save(registry)

    def restore(self, raw):
        registry = _validate_registry(raw, "restore source")
        return self.save(registry)


def _urllib_http(method, url, headers, body):
    import urllib.error
    import urllib.request

    request = urllib.request.Request(url, data=body, method=method, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as error:
        return error.code, error.read()


class DropboxRegistryBackend:
    """Authoritative registry on Dropbox with strict optimistic concurrency.

    Conditional write = files/upload with mode update=<rev observed at
    load>, strict_conflict=true, autorename=false (Dropbox API spec:
    mismatched rev is always a conflict under strict mode). On conflict or
    ambiguous transport failure the authoritative remote is read back and
    the update is accepted only if its digest matches ours; otherwise
    RegistryConflictError — never a blind overwrite retry. Before each
    overwrite the previous remote bytes are copied to `<path>.bak-<gen>`
    (mode add, best effort).
    """

    kind = "dropbox"

    def __init__(self, path, token=None, http=None, client_id=None, client_secret=None):
        raw_path = str(path or "/.apt-state/archive-registry.json")
        self.path = raw_path if raw_path.startswith("/") else "/" + raw_path
        if token is None:
            token = (
                os.environ.get("APT_ARCHIVE_STATE_DROPBOX_TOKEN")
                or os.environ.get("RCLONE_CONFIG_DROPBOX_ARCHIVE_TOKEN", "")
            )
        self._access, self._refresh, self._expiry = self._parse_token(token)
        self._client_id = client_id or os.environ.get("APT_ARCHIVE_STATE_DROPBOX_CLIENT_ID", "")
        self._client_secret = client_secret or os.environ.get(
            "APT_ARCHIVE_STATE_DROPBOX_CLIENT_SECRET", ""
        )
        self._http = http or _urllib_http
        self.rev = None
        self.generation = 0

    @staticmethod
    def _parse_token(token):
        text = str(token or "").strip()
        if not text:
            return "", "", None
        try:
            parsed = json.loads(text)
        except Exception:
            return text, "", None
        if isinstance(parsed, dict):
            return (
                str(parsed.get("access_token") or ""),
                str(parsed.get("refresh_token") or ""),
                str(parsed.get("expiry") or "") or None,
            )
        return text, "", None

    def _expired(self):
        if not self._expiry:
            return False
        try:
            expiry = datetime.fromisoformat(str(self._expiry).replace("Z", "+00:00"))
        except ValueError:
            return False
        if expiry.tzinfo is None:
            expiry = expiry.replace(tzinfo=timezone.utc)
        return (expiry - datetime.now(timezone.utc)).total_seconds() <= 60

    def _try_refresh(self):
        if not (self._refresh and self._client_id and self._client_secret):
            return False
        import urllib.parse

        body = urllib.parse.urlencode(
            {
                "grant_type": "refresh_token",
                "refresh_token": self._refresh,
                "client_id": self._client_id,
                "client_secret": self._client_secret,
            }
        ).encode()
        try:
            status, payload = self._http(
                "POST",
                "https://api.dropboxapi.com/oauth2/token",
                {"Content-Type": "application/x-www-form-urlencoded"},
                body,
            )
        except Exception:
            return False
        if status != 200:
            return False
        try:
            data = json.loads(payload.decode("utf-8"))
        except Exception:
            return False
        if not data.get("access_token"):
            return False
        self._access = str(data["access_token"])
        expires_in = int(data.get("expires_in") or 14400)
        from datetime import timedelta

        self._expiry = (datetime.now(timezone.utc) + timedelta(seconds=expires_in)).isoformat()
        return True

    def _headers(self, extra=None):
        if self._expired() and not self._try_refresh():
            raise RegistryAuthError(
                "Dropbox state access token expired and no refresh path "
                "(need refresh_token + APT_ARCHIVE_STATE_DROPBOX_CLIENT_ID/SECRET)"
            )
        if not self._access:
            raise RegistryAuthError("Dropbox state access token missing")
        headers = {"Authorization": f"Bearer {self._access}"}
        if extra:
            headers.update(extra)
        return headers

    def _check_auth(self, status, payload, what):
        if status == 401:
            raise RegistryAuthError(f"Dropbox state {what} unauthorized (HTTP 401)")

    def _post(self, url, extra_headers, body):
        # One refresh-and-retry on 401: a revoked/rotated access token
        # must not fail when a valid refresh token is available, even if
        # the cached expiry has not passed yet.
        status, payload = self._http("POST", url, self._headers(extra_headers), body)
        if status == 401 and self._try_refresh():
            status, payload = self._http("POST", url, self._headers(extra_headers), body)
        return status, payload

    def _metadata(self):
        status, body = self._post(
            "https://api.dropboxapi.com/2/files/get_metadata",
            {"Content-Type": "application/json"},
            json.dumps({"path": self.path, "include_deleted": False}).encode(),
        )
        self._check_auth(status, body, "get_metadata")
        if status == 409 and b"not_found" in body:
            raise RegistryMissingError(f"authoritative registry missing at {self.path}")
        if status != 200:
            raise RegistryStateError(f"state get_metadata failed HTTP {status}")
        return json.loads(body.decode("utf-8"))

    def _download(self, path):
        arg = json.dumps({"path": path})
        return self._post(
            "https://content.dropboxapi.com/2/files/download",
            {"Dropbox-API-Arg": arg},
            b"",
        )

    def load(self):
        meta = self._metadata()
        status, body = self._download(self.path)
        self._check_auth(status, body, "download")
        if status == 409 and b"not_found" in body:
            raise RegistryMissingError(f"authoritative registry missing at {self.path}")
        if status != 200:
            raise RegistryStateError(f"state download failed HTTP {status}")
        registry = _validate_registry(body, self.path)
        self.rev = str(meta.get("rev") or "") or None
        self.generation = int(registry.get("generation", 0) or 0)
        return registry, self.rev

    def _upload(self, payload, mode, path=None):
        arg = {
            "path": path or self.path,
            "mode": mode,
            "autorename": False,
            "strict_conflict": True,
            "mute": True,
        }
        return self._post(
            "https://content.dropboxapi.com/2/files/upload",
            {"Dropbox-API-Arg": json.dumps(arg)},
            payload,
        )

    def _backup_current(self):
        if not self.rev:
            return
        try:
            status, body = self._download(self.path)
            if status != 200:
                return
            backup_path = f"{self.path}.bak-{self.generation}"
            self._upload(body, {".tag": "add"}, path=backup_path)
        except Exception:
            pass  # best effort: the conditional write below is the commit

    def _confirm_committed(self, registry, generation):
        # Ambiguous/conflict readback: accept only an exact digest match.
        remote, _rev = self.load()
        if remote.get("digest") == registry.get("digest"):
            self.generation = generation
            return generation
        raise RegistryConflictError(
            "remote registry changed under us; refusing blind overwrite"
        )

    def save(self, registry):
        if self.rev is None:
            try:
                self.load()
            except RegistryMissingError:
                raise RegistryStateError(
                    "authoritative remote registry missing; run --archive-state-init first"
                ) from None
        new_generation = self.generation + 1
        _stamp_registry(registry, new_generation)
        payload = _registry_bytes(registry)
        self._backup_current()
        try:
            status, body = self._upload(payload, {".tag": "update", "update": self.rev})
        except Exception:
            return self._confirm_committed(registry, new_generation)
        self._check_auth(status, body, "upload")
        if status == 200:
            meta = json.loads(body.decode("utf-8"))
            self.rev = str(meta.get("rev") or self.rev)
            self.generation = new_generation
            return new_generation
        if status == 409:
            return self._confirm_committed(registry, new_generation)
        raise RegistryStateError(f"state upload failed HTTP {status}")

    def initialize(self, registry):
        generation = int(registry.get("generation", 0) or 0) or 1
        _stamp_registry(registry, generation)
        status, body = self._upload(_registry_bytes(registry), {".tag": "add"})
        self._check_auth(status, body, "initialize")
        if status == 200:
            meta = json.loads(body.decode("utf-8"))
            self.rev = str(meta.get("rev") or "") or None
            self.generation = generation
            return generation
        if status == 409:
            raise RegistryConflictError(
                "remote registry already exists; use --archive-state-status or --archive-state-restore"
            )
        raise RegistryStateError(f"state initialize failed HTTP {status}")

    def restore(self, raw):
        # Anti-rollback: back up the current remote first, then stamp a
        # generation greater than the current remote one so restoring an
        # old backup can never move the authoritative generation backwards
        # and silently drop later checkpoints.
        registry = _validate_registry(raw, "restore source")
        try:
            self.load()
            remote_generation = self.generation
            mode = {".tag": "update", "update": self.rev}
            self._backup_current()
        except RegistryMissingError:
            remote_generation = 0
            mode = {".tag": "add"}
        imported = int(registry.get("generation", 0) or 0)
        new_generation = (
            max(imported, remote_generation + 1) if mode[".tag"] == "update" else max(imported, 1)
        )
        _stamp_registry(registry, new_generation)
        status, body = self._upload(_registry_bytes(registry), mode)
        self._check_auth(status, body, "restore")
        if status == 200:
            meta2 = json.loads(body.decode("utf-8"))
            self.rev = str(meta2.get("rev") or self.rev)
            self.generation = new_generation
            return new_generation
        if status == 409:
            return self._confirm_committed(registry, new_generation)
        raise RegistryStateError(f"state restore failed HTTP {status}")

    def health(self):
        registry, rev = self.load()
        return {
            "backend": self.kind,
            "generation": int(registry.get("generation", 0) or 0),
            "digest": registry.get("digest"),
            "notices": len(registry.get("notices", {})),
            "updated_at": registry.get("updated_at"),
            "rev_present": bool(rev),
        }


def make_registry_backend(registry_path):
    kind = (os.environ.get("APT_ARCHIVE_STATE_BACKEND", "local") or "local").strip().lower()
    if kind == "local":
        return LocalRegistryBackend(registry_path)
    if kind == "dropbox":
        return DropboxRegistryBackend(
            os.environ.get("APT_ARCHIVE_STATE_PATH", "/.apt-state/archive-registry.json")
        )
    raise RegistryStateError(f"unknown APT_ARCHIVE_STATE_BACKEND: {kind}")


def state_status(backend):
    return backend.health()


def state_export(backend, dest_path):
    registry, _rev = backend.load()
    Path(dest_path).write_bytes(_registry_bytes(registry))
    return {
        "backend": backend.kind,
        "generation": int(registry.get("generation", 0) or 0),
        "digest": registry.get("digest"),
        "notices": len(registry.get("notices", {})),
        "exported_to": str(dest_path),
    }


def state_init(backend, local_path):
    local = LocalRegistryBackend(local_path)
    if not local.path.exists():
        raise RegistryStateError(f"local registry not found for init: {local_path}")
    registry, _rev = local.load()
    generation = backend.initialize(registry)
    return {
        "backend": backend.kind,
        "generation": generation,
        "digest": registry.get("digest"),
        "notices": len(registry.get("notices", {})),
    }


def state_restore(backend, src_path):
    generation = backend.restore(Path(src_path).read_bytes())
    registry, _rev = backend.load()
    return {
        "backend": backend.kind,
        "generation": generation,
        "digest": registry.get("digest"),
        "notices": len(registry.get("notices", {})),
    }


class PrivateArchive:
    def __init__(self, registry_path, lock_path, destinations, runner=None, backend=None):
        self.registry_path = Path(registry_path)
        self.lock_path = Path(lock_path)
        self.destinations = list(destinations)
        self.runner = runner or self._run
        self.backend = backend or make_registry_backend(self.registry_path)
        if os.environ.get("APT_REQUIRE_REMOTE_STATE") == "1" and self.backend.kind == "local":
            raise RegistryStateError(
                "BLOCKED: authoritative remote state required (APT_REQUIRE_REMOTE_STATE=1) "
                "but registry backend is local"
            )

    @staticmethod
    def _run(command, input=None, timeout=None):
        return subprocess.run(command, input=input, capture_output=True, timeout=timeout)

    def target_for(self, destination, path):
        return f"{destination['remote']}:{destination['root'].rstrip('/')}/{path}"

    def _stat(self, target):
        """Remote object size, or None when the object does not exist."""
        result = self.runner(["rclone", "lsjson", "--stat", target], timeout=RCLONE_TIMEOUT)
        if result.returncode != 0:
            stderr = _text(result.stderr)
            if _absent(stderr):
                return None
            raise AccessError(f"rclone lsjson failed for {target}: {stderr.strip()}")
        payload = json.loads(_text(result.stdout) or "[]")
        entries = payload if isinstance(payload, list) else [payload]
        entries = [entry for entry in entries if entry.get("Path") or entry.get("Name")]
        if not entries:
            return None
        return entries[0].get("Size", 0)

    def _cat(self, target):
        """Remote bytes. Raises FileNotFoundError when rclone confirms the
        object is absent; AccessError when the remote state is unknown."""
        result = self.runner(["rclone", "cat", target], timeout=RCLONE_TIMEOUT)
        if result.returncode != 0:
            stderr = _text(result.stderr)
            if _absent(stderr):
                raise FileNotFoundError(f"object not found: {target}")
            raise AccessError(f"rclone cat failed for {target}: {stderr.strip()}")
        stdout = result.stdout
        return stdout.encode() if isinstance(stdout, str) else stdout

    def _rcat(self, target, content):
        result = self.runner(["rclone", "rcat", target], input=content, timeout=RCLONE_TIMEOUT)
        if result.returncode != 0:
            raise UploadError(
                f"rclone rcat failed for {target}: {_text(result.stderr).strip()}"
            )

    def _existing_matches(self, destination, target, file):
        """True when the remote object already holds these exact bytes."""
        content = (self._contents or {}).get(file["path"], b"")
        native = self._verify_file_native(destination, target, file, content)
        if native is not None:
            return native
        # Native hash unavailable (or no native kind): read back and compare
        # bytes; never trust size alone, and let AccessError fail closed.
        remote = self._cat(target)
        return len(remote) == file["size"] and _sha256(remote) == file["sha256"]

    def _upload_missing(self, destination, manifest, record):
        self._contents = manifest.get("contents") or {}
        failed = False
        for file in manifest["files"]:
            path = file["path"]
            target = self.target_for(destination, f"{manifest['package_path']}/{path}")
            existing = self._stat(target)
            if existing is not None and existing != file["size"]:
                record["status"] = "conflict"
                record["files"][path] = {"status": "conflict", "remote_id": None}
                record["last_error"] = f"existing object differs for {path}"
                return
            if existing is not None:
                if self._existing_matches(destination, target, file):
                    record["files"][path] = {"status": "uploaded", "remote_id": None}
                    continue
                # Same size, different bytes. Source originals are NEVER
                # overwritten (immutable archive): a differing source object
                # is a conflict for the operator/revision flow to resolve.
                # Regenerable derived files (README.pdf, <stem>.md) may be
                # replaced only when this destination was verified under a
                # different manifest digest.
                _is_source = file.get("source_url") is not None or (
                    path.lower().endswith(".pdf") and path.lower() != "readme.pdf"
                )
                if _is_source:
                    record["status"] = "conflict"
                    record["files"][path] = {"status": "conflict", "remote_id": None}
                    record["last_error"] = f"existing source object differs for {path}"
                    return
                registry = self.load_registry()
                entry = registry.get("notices", {}).get(str(manifest.get("notice_id") or ""), {})
                previous = (entry.get("destinations", {}).get(destination.get("name"), {}) or {})
                if previous.get("status") != "verified" or previous.get("manifest_digest") == manifest["manifest_digest"]:
                    record["status"] = "conflict"
                    record["files"][path] = {"status": "conflict", "remote_id": None}
                    record["last_error"] = f"existing object differs for {path}"
                    return
            try:
                self._rcat(target, manifest["contents"][path])
            except UploadError as error:
                # One bad file must not block the rest of the package.
                record["last_error"] = str(error)
                record["files"][path] = {"status": "pending", "remote_id": None}
                failed = True
                continue
            record["files"][path] = {"status": "uploaded", "remote_id": None}
        if failed:
            record["status"] = "partial"

    def _remote_hashes(self, target):
        """Native hashes exposed by the remote, or {} when none/unavailable."""
        result = self.runner(
            ["rclone", "lsjson", "--stat", "--hash", target], timeout=RCLONE_TIMEOUT
        )
        if result.returncode != 0:
            return {}
        payload = json.loads(_text(result.stdout) or "[]")
        entries = payload if isinstance(payload, list) else [payload]
        for entry in entries:
            if entry.get("Path") or entry.get("Name"):
                return {str(k).lower(): str(v).lower() for k, v in (entry.get("Hashes") or {}).items()}
        return {}

    def _verify_file_native(self, destination, target, file, content):
        """True/False when a comparable native hash exists, None to fall back to cat."""
        kind = _NATIVE_HASH.get(str(destination.get("name") or "").lower())
        if not kind:
            return None
        remote = self._remote_hashes(target).get(kind)
        if remote is None:
            return None
        expected = _dropbox_content_hash(content) if kind == "dropbox" else file["sha256"]
        return remote == expected

    def _verify(self, destination, manifest, record):
        for file in manifest["files"]:
            path = file["path"]
            target = self.target_for(destination, f"{manifest['package_path']}/{path}")
            contents = manifest.get("contents") or {}
            native = self._verify_file_native(destination, target, file, contents.get(path, b""))
            if native is None:
                remote = self._cat(target)
                method = "cat-readback"
                ok = len(remote) == file["size"] and _sha256(remote) == file["sha256"]
            else:
                method = "native-hash"
                ok = native
            if not ok:
                record["status"] = "partial"
                record["verify_method"] = method
                record["files"][path] = {"status": "pending", "remote_id": None}
                record["last_error"] = f"verification mismatch for {path}"
                return False
            record["files"][path] = {"status": "verified", "remote_id": None}
            record["verify_method"] = method
        return True

    def _write_meta(self, destination, manifest):
        """Write index/manifest/marker JSON into _tecnico/ after verification."""
        marker = {
            "manifest_digest": manifest["manifest_digest"],
            "notice_fingerprint": manifest["notice_fingerprint"],
            "notice_id": manifest.get("notice_id", ""),
            "act_date": manifest.get("act_date", ""),
            "act_number": manifest.get("act_number", ""),
            "conversion_notes": manifest.get("conversion_notes", []),
            "conversion_fingerprint": manifest.get("conversion_fingerprint"),
            "readme_pdf_sha256": manifest.get("readme_pdf_sha256"),
            "files": [
                {"path": file["path"], "sha256": file["sha256"], "size": file["size"]}
                for file in manifest["files"]
            ],
        }
        index = {
            "notice_id": manifest.get("notice_id", ""),
            "manifest_digest": manifest["manifest_digest"],
            "act_date": manifest.get("act_date", ""),
            "act_year": manifest.get("act_year", ""),
            "act_number": manifest.get("act_number", ""),
            "package_path": manifest["package_path"],
            "files": marker["files"],
        }
        bodies = {
            COMPLETION_MARKER: json.dumps(marker, sort_keys=True, indent=2).encode("utf-8") + b"\n",
            f"{META_DIR}/{INDEX_FILE}": json.dumps(index, sort_keys=True, indent=2).encode("utf-8") + b"\n",
            f"{META_DIR}/{MANIFEST_FILE}": json.dumps(marker, sort_keys=True, indent=2).encode("utf-8") + b"\n",
        }
        # The generated sheet owns README.md only when no source document does:
        # files[] already carries a source README.md (uploaded+verified above),
        # so writing the sheet over it would destroy the source bytes.
        if not any(f["path"].lower() == "readme.md" for f in manifest["files"]):
            bodies["README.md"] = (manifest.get("readme") or "").encode("utf-8")
        for relative, body in bodies.items():
            target = self.target_for(destination, f"{manifest['package_path']}/{relative}")
            try:
                current = self._cat(target)
            except FileNotFoundError:
                current = None  # confirmed absent: safe to write
            except AccessError as error:
                raise UploadError(f"technical file state unknown at {target}: {error}")
            if current == body:
                continue
            self._rcat(target, body)
            try:
                roundtrip = self._cat(target)
            except (AccessError, FileNotFoundError) as error:
                raise UploadError(f"technical file did not round-trip at {target}: {error}")
            if roundtrip != body:
                raise UploadError(f"technical file did not round-trip at {target}")

    def _write_marker(self, destination, manifest, record):
        self._write_meta(destination, manifest)

    def transfer(self, destination, manifest):
        """Copy, verify and mark one destination. A marker is written only after verification."""
        record = {
            "remote": destination["remote"],
            "root": destination["root"],
            "status": "pending",
            "manifest_digest": manifest["manifest_digest"],
            "files": {},
            "last_attempt": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "last_error": None,
        }
        try:
            self._upload_missing(destination, manifest, record)
            if record["status"] != "pending":
                return record
            if not self._verify(destination, manifest, record):
                return record
            self._write_marker(destination, manifest, record)
        except UploadError as error:
            record["status"] = "partial"
            record["last_error"] = str(error)
            return record
        except RuntimeError as error:
            record["status"] = "access-error"
            record["last_error"] = str(error)
            return record
        record["status"] = "verified"
        return record

    def load_registry(self):
        registry, _rev = self.backend.load()
        return registry

    def save_registry(self, registry):
        # Backend stamps generation/digest (local atomic file, or Dropbox
        # conditional update) and mutates `registry` in place.
        self.backend.save(registry)

    def stage_notice(self, notice, fingerprint, documents, progress=None):
        """Archive one notice to every destination. No Telegram message is ever sent here.

        `progress` (optional callable) receives one human-readable line per
        destination step on stderr; silent by default for library/test use.
        """
        manifest = build_manifest(notice, fingerprint, documents)

        with single_writer(self.lock_path):
            registry = self.load_registry()
            key = str(notice.get("id") or fingerprint)
            entry = registry["notices"].setdefault(key, {})
            entry.update(
                {
                    "notice_id": str(notice.get("id") or ""),
                    "fingerprint": fingerprint,
                    "content_checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                    # Fingerprint is stored only on fully successful conversion:
                    # caching a failed conversion would pin it forever (H2).
                    "conversion_fingerprint": (None if _conversion_failed(manifest.get("conversion_notes"))
                                                  else manifest.get("conversion_fingerprint")),
                    "conversion_notes": manifest.get("conversion_notes", []),
                    "readme_sha256": _sha256((manifest.get("readme") or "").encode()),
                    "readme_canonical_sha256": _readme_canonical_sha256(manifest.get("readme") or ""),
                    "manifest_digest": manifest["manifest_digest"],
                    "package_path": manifest["package_path"],
                    "act_date": manifest.get("act_date", ""),
                    "act_number": manifest.get("act_number", ""),
                    "files": [
                        {
                            "path": f"{manifest['package_path']}/{file['path']}",
                            "source_url": file["source_url"],
                            "sha256": file["sha256"],
                            "size": file["size"],
                            "status": "available",
                            **({"text_sha256": file["text_sha256"]} if file.get("text_sha256") else {}),
                            **({"page_sha256s": file["page_sha256s"]} if file.get("page_sha256s") else {}),
                        }
                        for file in manifest["files"]
                    ],
                }
            )
            entry.setdefault("destinations", {})
            # A successful stage supersedes any attachment-error marker
            # recorded by an earlier blocked fetch (CUT-02 skeleton rows).
            entry.pop("attachment_error", None)
            self.save_registry(registry)

            # Destinations are independent: run Dropbox+Drive concurrently.
            # Registry writes stay serialized in this thread after each joins.
            from concurrent.futures import ThreadPoolExecutor

            outcomes = {}
            with ThreadPoolExecutor(max_workers=max(1, len(self.destinations))) as pool:
                futures = {
                    pool.submit(self.transfer, destination, manifest): destination
                    for destination in self.destinations
                }
                for future, destination in futures.items():
                    if progress:
                        progress(f"atto {notice.get('id')}: invio a {destination['name']}...")
                    outcomes[destination["name"]] = future
            results = {}
            for destination in self.destinations:
                record = outcomes[destination["name"]].result()
                results[destination["name"]] = record
                entry["destinations"][destination["name"]] = record
                self.save_registry(registry)
                if progress:
                    label = "verificato" if record["status"] == "verified" else record["status"]
                    progress(
                        f"atto {notice.get('id')}: {destination['name']} {label}"
                        + (f" ({record['last_error']})" if record.get("last_error") else "")
                    )

        return {
            "ok": all(record["status"] == "verified" for record in results.values()),
            "manifest_digest": manifest["manifest_digest"],
            "package_path": manifest["package_path"],
            "destinations": results,
        }

    def _fetch_verified_bytes(self, destination, package_path, files):
        """Bytes of the verified source files already in one destination.

        Only %PDF payloads are read back: they feed the conversion. Each
        readback is hash-checked before use; any mismatch or unknown remote
        state raises, so `refresh_readme` fails closed instead of converting
        bytes that are not the verified ones.
        """
        contents = {}
        for file in files:
            name = Path(file["path"]).name
            target = self.target_for(destination, f"{package_path}/{name}")
            body = self._cat(target)
            if len(body) != file.get("size") or _sha256(body) != file.get("sha256"):
                raise UploadError(f"verified bytes mismatch at {target}")
            if name.lower().endswith(".pdf") and body[:4] == b"%PDF":
                contents[name] = body
        return contents

    def _upload_converted(self, destination, manifest, source_files):
        """Upload/refresh only the converted side files; sources untouched.

        Converted files are our own deterministic output (README.pdf,
        <stem>.md): a stale copy with different bytes is regenerated output,
        safe to overwrite and then re-verify by hash/readback. Source files
        are never written here at all (ADR 0018 conflict rules apply to them
        in `transfer`, not to regenerable conversions).
        """
        self._contents = manifest.get("contents") or {}
        try:
            for file in manifest["files"]:
                if file["path"] in source_files:
                    continue
                target = self.target_for(destination, f"{manifest['package_path']}/{file['path']}")
                existing = self._stat(target)
                if existing is not None and self._existing_matches(destination, target, file):
                    continue
                self._rcat(target, manifest["contents"][file["path"]])
                if not self._existing_matches(destination, target, file):
                    raise UploadError(f"converted file did not verify at {target}")
        finally:
            self._contents = {}

    def verify_notice(self, notice_id):
        """Read-only remote verification for one notice (SYNC-01).

        Compares the registry manifest digest and every manifest file
        against both destinations. Drive uses its native sha256;
        Dropbox falls back to full cat readback (its content hash needs
        the local bytes, which a standalone verify does not have).
        Size or the completion marker alone never count as proof.
        """
        registry = self.load_registry()
        key = str(notice_id)
        entry = registry["notices"].get(key)
        if entry is None:
            return {"notice_id": key, "status": "unknown-notice", "destinations": {}}
        package_path = entry.get("package_path") or ""
        report = {
            "notice_id": key,
            "package_path": package_path,
            "status": "ok",
            "destinations": {},
        }
        for dest in self.destinations:
            name = dest.get("name", "?")
            findings = []
            manifest_target = self.target_for(dest, f"{package_path}/{META_DIR}/{MANIFEST_FILE}")
            try:
                raw = self._cat(manifest_target)
            except FileNotFoundError:
                report["destinations"][name] = {
                    "status": "missing-manifest",
                    "findings": [f"manifest missing: {META_DIR}/{MANIFEST_FILE}"],
                }
                continue
            except AccessError as error:
                report["destinations"][name] = {
                    "status": "access-error",
                    "findings": [str(error)[:200]],
                }
                continue
            try:
                remote_manifest = json.loads(raw.decode("utf-8"))
            except Exception as error:
                report["destinations"][name] = {
                    "status": "corrupt-manifest",
                    "findings": [str(error)[:200]],
                }
                continue
            if remote_manifest.get("manifest_digest") != entry.get("manifest_digest"):
                findings.append("manifest-digest mismatch vs registry")
            # The expected inventory comes from the registry, never from
            # the remote manifest alone: a tampered manifest that simply
            # omits files must not verify clean.
            # Registry file paths are package-qualified; manifest paths
            # are package-relative. Normalize before comparing sets.
            _prefix = package_path.rstrip("/") + "/"

            def _relative(path):
                text = str(path)
                return text[len(_prefix):] if text.startswith(_prefix) else text

            expected_files = {_relative(f["path"]): f for f in entry.get("files", [])}
            remote_files = {f.get("path"): f for f in remote_manifest.get("files", [])}
            for relative in sorted(set(expected_files) - set(remote_files)):
                findings.append(f"missing from remote manifest: {relative}")
            for relative in sorted(set(remote_files) - set(expected_files)):
                findings.append(f"unexpected in remote manifest: {relative}")
            for file in entry.get("files", []):
                relative = _relative(file["path"])
                target = self.target_for(dest, f"{package_path}/{relative}")
                try:
                    native_ok = None
                    if str(dest.get("name") or "").lower() == "drive":
                        native_ok = self._verify_file_native(dest, target, file, b"")
                    if native_ok is not None:
                        ok = native_ok
                    else:
                        remote = self._cat(target)
                        ok = len(remote) == file.get("size") and _sha256(remote) == file.get("sha256")
                except FileNotFoundError:
                    findings.append(f"missing object: {relative}")
                    continue
                except AccessError as error:
                    findings.append(f"access error {relative}: {str(error)[:120]}")
                    continue
                if not ok:
                    findings.append(f"hash mismatch: {relative}")
            status = "ok" if not findings else "mismatch"
            if any(f.startswith("missing") for f in findings):
                status = "missing"
            report["destinations"][name] = {"status": status, "findings": findings}
        if any(v["status"] != "ok" for v in report["destinations"].values()):
            report["status"] = "findings"
        return report

    def refresh_readme(self, notice, fingerprint):
        """Rewrite README/_tecnico and backfill conversions for a verified act.

        Source PDFs are already verified in Ced, so they are not re-fetched
        from the source or re-uploaded: their real bytes are read back from
        ONE destination (hash-checked) and `build_manifest` regenerates the
        same README text, README.pdf and `<stem>.md` conversions `stage_notice`
        would produce today. Only the converted side files missing/different
        in each destination are uploaded; source PDFs are never touched.
        Acts archived before conversions existed therefore gain README.pdf
        and attachment markdown on the next run.
        """
        with single_writer(self.lock_path):
            registry = self.load_registry()
            key = str(notice.get("id") or fingerprint)
            entry = registry["notices"].get(key) or {}
            # Dedup defensively: a legacy registry could list a converted file
            # twice (e.g. README.pdf) which would break _convert_act collisions.
            # Converted side files (README.pdf, <stem>.md) are never sources:
            # a previous refresh registered them in entry["files"], and treating
            # them as sources would pin their stale bytes (empty content) over
            # the regenerated conversions. Always regenerate them.
            seen = {}
            for f in entry.get("files", []):
                name = Path(f["path"]).name
                low = name.lower()
                # Generated conversions carry source_url=None; a source file
                # that merely shares the name (README.pdf/foo.md attachment,
                # with its real URL) must stay a source, never be regenerated
                # over or overwritten (collision handling in _convert_act).
                if f.get("source_url") is None and (
                    low == "readme.pdf" or (low.endswith(".md") and low != "readme.md")
                ):
                    continue
                seen.setdefault(name, f)
            source_files = [
                {"path": name, "source_url": f.get("source_url"),
                 "sha256": f.get("sha256"), "size": f.get("size", 0)}
                for name, f in seen.items()
            ]
            package_path = entry.get("package_path") or ""
            # Cache (OCR-05): sources and converter unchanged since the last
            # verified conversion -> do not re-run OCR at all. The sheet
            # digest is rebuilt from registry rows exactly as build_manifest
            # built it; any mismatch falls through to full regeneration.
            expected_fp = conversion_fingerprint_for(source_files)
            if (expected_fp and entry.get("conversion_fingerprint") == expected_fp and entry.get("files")
                    and not _conversion_failed(entry.get("conversion_notes"))):
                seen_files = {}
                for f in entry["files"]:
                    seen_files.setdefault(Path(f["path"]).name, {
                        "path": Path(f["path"]).name,
                        "sha256": f.get("sha256"), "size": f.get("size", 0)})
                day = _notice_day(notice)
                rebuilt = build_readme(notice, {
                    "act_date": day,
                    "act_year": _notice_year(notice, day),
                    "act_number": _notice_number(notice.get("number")),
                    "files": list(seen_files.values()),
                    "package_path": package_path,
                })
                if entry.get("readme_canonical_sha256") and _readme_canonical_sha256(rebuilt) == entry["readme_canonical_sha256"]:
                    return True
            # Regenerate conversions from the verified bytes already in Ced.
            # The first destination is the readback source; hash checks in
            # _fetch_verified_bytes fail closed on any mismatch.
            contents = {}
            if self.destinations:
                contents = self._fetch_verified_bytes(
                    self.destinations[0], package_path, source_files
                )
            documents = [
                {"source_url": f.get("source_url"), "filename": f["path"],
                 "content": contents.get(f["path"], b"")}
                for f in source_files
            ]
            manifest = build_manifest(
                notice, fingerprint, documents,
                package_path_override=package_path or None,
            )
            # Source rows keep registry hashes/sizes (build_manifest hashed the
            # b"" placeholders for non-PDF files); converted rows come from the
            # regenerated manifest. package_path comes from the registry: the
            # folder in Ced never moves on a refresh.
            source_names_set = {f["path"] for f in source_files}
            manifest["files"] = list(source_files) + [
                f for f in manifest["files"]
                if f["path"] not in source_names_set
            ]
            # Populate the text fingerprint for legacy source rows from the
            # verified Ced bytes, so revalidation compares content, not the
            # per-download regenerated byte stream.
            for _row in source_files:
                if _row["path"].lower().endswith(".pdf"):
                    _body = contents.get(_row["path"], b"")
                    _th = pdf_text_fingerprint(_body)
                    if _th:
                        _row["text_sha256"] = _th
                    _pages = pdf_page_fingerprints(_body)
                    if _pages:
                        _row["page_sha256s"] = _pages
            # build_manifest hashed b"" placeholders for non-PDF sources, so
            # its conversion fingerprint can never match the registry-based
            # expectation. Recompute from the patched rows (real hashes).
            _fp = conversion_fingerprint_for(source_files)
            if _fp:
                manifest["conversion_fingerprint"] = _fp
            # Non-PDF sources were fed as b"" placeholders, so the sheet built
            # inside build_manifest lists them as 0 byte. Rebuild it from the
            # patched rows (and re-render README.pdf) so sizes converge and
            # the act does not look stale on every subsequent run (M2).
            _day = _notice_day(notice)
            _rebuilt = build_readme(notice, {
                "act_date": _day,
                "act_year": _notice_year(notice, _day),
                "act_number": _notice_number(notice.get("number")),
                "files": manifest["files"],
                "package_path": manifest["package_path"],
            })
            if _rebuilt != manifest["readme"]:
                manifest["readme"] = _rebuilt
                if "README.pdf" in manifest.get("contents", {}):
                    _pdf_body = _render_readme_pdf(_rebuilt)
                    if _pdf_body is not None:
                        manifest["contents"]["README.pdf"] = _pdf_body
                        if isinstance(manifest.get("conversion_contents"), dict):
                            manifest["conversion_contents"]["README.pdf"] = _pdf_body
                        manifest["readme_pdf_sha256"] = _sha256(_pdf_body)
                        for _row in manifest["files"]:
                            if _row["path"] == "README.pdf":
                                _row["sha256"] = _sha256(_pdf_body); _row["size"] = len(_pdf_body)
                    else:
                        manifest["contents"].pop("README.pdf", None)
                        if isinstance(manifest.get("conversion_contents"), dict):
                            manifest["conversion_contents"].pop("README.pdf", None)
                        manifest["files"] = [f for f in manifest["files"] if f["path"] != "README.pdf"]
                        manifest.setdefault("conversion_notes", []).append("README.pdf:re-render-failed")
            inventory = json.dumps(
                [[f["path"], f["sha256"], f["size"]] for f in manifest["files"]],
                sort_keys=True, separators=(",", ":"),
            )
            manifest["manifest_digest"] = _sha256(inventory.encode())
            digest = _sha256(manifest["readme"].encode())
            source_names = {f["path"] for f in source_files}
            converted = [f for f in manifest["files"] if f["path"] not in source_names]
            already = (
                entry.get("readme_sha256") == digest
                and {f["path"] for f in entry.get("files", [])}
                >= {f["path"] for f in manifest["files"]}
            )
            if already and entry.get("readme_canonical_sha256") and entry.get("conversion_fingerprint"):
                return True
            # Legacy entry without cache fields: fall through once to
            # persist them (uploads still skip remotely matching files).
            for destination in self.destinations:
                # Verify this destination's source files before attesting the
                # manifest there: readback from destinations[0] alone does
                # not prove the other copies are intact. Direct cat compare:
                # manifest contents hold placeholders for non-PDF sources, so
                # native-hash verification against them would false-fail.
                for _file in manifest["files"]:
                    if _file["path"] not in source_names:
                        continue
                    _target = self.target_for(destination, f"{manifest['package_path']}/{_file['path']}")
                    _remote = self._cat(_target)
                    if len(_remote) != _file["size"] or _sha256(_remote) != _file["sha256"]:
                        raise UploadError(f"source verification failed at {_target}")
                self._upload_converted(destination, manifest, source_names)
                self._write_meta(destination, manifest)
            entry["readme_sha256"] = digest
            entry["readme_canonical_sha256"] = _readme_canonical_sha256(manifest.get("readme") or "")
            entry["readme_pdf_sha256"] = manifest.get("readme_pdf_sha256")
            entry["conversion_fingerprint"] = (None if _conversion_failed(manifest.get("conversion_notes"))
                                                else manifest.get("conversion_fingerprint"))
            entry["conversion_notes"] = manifest.get("conversion_notes", [])
            for _name, _record in (entry.get("destinations") or {}).items():
                if isinstance(_record, dict):
                    _record["manifest_digest"] = manifest["manifest_digest"]
            entry["fingerprint"] = fingerprint
            entry["manifest_digest"] = manifest["manifest_digest"]
            # Registry files keep the full Ced path form, source rows first.
            entry["files"] = [
                {
                    "path": f"{manifest['package_path']}/{f['path']}",
                    "source_url": f.get("source_url"),
                    "sha256": f["sha256"],
                    "size": f["size"],
                    **({"text_sha256": f["text_sha256"]} if f.get("text_sha256") else {}),
                    **({"page_sha256s": f["page_sha256s"]} if f.get("page_sha256s") else {}),
                }
                for f in manifest["files"]
            ]
            registry["notices"][key] = entry
            self.save_registry(registry)
            return True


def build_indexes(notices, registry):
    """Global + per-year indexes mirroring public/index.json (GitHub Actions).

    Notices are sorted oldest -> newest (published, then number, then id).
    Each row keeps the INDEX_FIELDS values plus the local Ced paths, so the
    same data feeds Telegram, Actions and the Ced folders without drift.
    """
    def sort_key(row):
        number = row.get("number")
        try:
            number_key = (0, int(number), "")
        except (TypeError, ValueError):
            number_key = (1, 0, str(number or ""))
        return (str(row.get("published") or ""), number_key, str(row.get("id") or ""))

    rows = []
    for notice in notices:
        entry = registry.get("notices", {}).get(str(notice.get("id") or ""), {})
        files = entry.get("files") or []
        row = {field: notice.get(field) for field in (
            "id", "title", "category", "sector", "published", "expires",
            "year", "number", "status", "detail_url", "document_url", "attachment_urls",
        )}
        row["package_path"] = entry.get("package_path", "")
        row["local_files"] = [f["path"] for f in files]
        rows.append(row)
    rows.sort(key=sort_key)
    return rows


def render_index_markdown(rows, heading):
    lines = [f"# {heading}", "", f"Totale atti: {len(rows)}", ""]
    for row in rows:
        detail = row.get("package_path") or ""
        lines.append(f"- {row.get('published') or ''} - {row.get('title') or ''} "
                     f"(`{row.get('number') or ''}/{row.get('year') or ''}`)")
        if detail:
            lines.append(f"  - Cartella Ced: `{detail}`")
        if row.get("detail_url"):
            lines.append(f"  - [Atto ufficiale]({row['detail_url']})")
        if row.get("document_url"):
            lines.append(f"  - [PDF ufficiale]({row['document_url']})")
        for url in row.get("attachment_urls") or []:
            lines.append(f"  - [Allegato]({url})")
    return "\n".join(lines) + "\n"


def build_delivery_ledger(registry, telegram_index):
    """Unified per-notice delivery view (derived, never a new source of truth).

    Merges the private archive registry with the public telegram index
    (publication_state.py shape). Telegram counts as delivered only when a
    publication fingerprint matches the registry fingerprint exactly;
    mere id membership is ambiguous (never infer delivery from the index).
    Sanitized: document entries keep only message/file identifiers.
    """
    notices = (registry or {}).get("notices", {}) or {}
    tg_notices = (telegram_index or {}).get("notices", {}) or {}
    ledger = {}
    for notice_id in sorted(set(notices) | set(tg_notices)):
        entry = notices.get(notice_id, {}) or {}
        fingerprint = entry.get("fingerprint")
        publications = []
        for pub in tg_notices.get(notice_id, []) or []:
            if not isinstance(pub, dict):
                continue
            docs = []
            for doc in pub.get("documents", []) or []:
                if isinstance(doc, dict):
                    docs.append({k: doc[k] for k in ("message_id", "file_id", "id") if k in doc})
                else:
                    docs.append({"message_id": doc})
            publications.append({
                "fingerprint": pub.get("fingerprint"),
                "text_message_id": pub.get("text_message_id"),
                "documents": docs,
            })
        if publications and any(p["fingerprint"] == fingerprint and fingerprint for p in publications):
            tg_status = "delivered"
        elif publications:
            tg_status = "ambiguous"
        else:
            tg_status = "missing"
        destinations = {}
        for name, record in sorted((entry.get("destinations") or {}).items()):
            if isinstance(record, dict):
                destinations[name] = {
                    k: record.get(k)
                    for k in ("status", "manifest_digest", "last_attempt", "last_error", "verify_method")
                }
        ledger[notice_id] = {
            "notice_id": notice_id,
            "fingerprint": fingerprint,
            "telegram": {"status": tg_status, "publications": publications},
            "destinations": destinations,
            "conversions": {
                "fingerprint": entry.get("conversion_fingerprint"),
                "notes": entry.get("conversion_notes", []),
            },
            "revisions": entry.get("revisions", []),
            "source_revision_alert": bool(entry.get("source_revision_alert")),
            "content_checked_at": entry.get("content_checked_at"),
        }
    return ledger


def delivery_status_counts(ledger):
    """Sanitized aggregate counts over a delivery ledger (public-safe)."""
    counts = {
        "discovered": len(ledger),
        "telegram_delivered": 0, "telegram_ambiguous": 0, "telegram_missing": 0,
        "revision_detected": 0, "conversion_cached": 0, "conversion_pending": 0,
    }
    destinations = {}
    for record in ledger.values():
        tg = str((record.get("telegram") or {}).get("status"))
        counts[f"telegram_{tg}"] = counts.get(f"telegram_{tg}", 0) + 1
        for name, dest in (record.get("destinations") or {}).items():
            bucket = destinations.setdefault(name, {})
            status = str(dest.get("status") or "pending")
            bucket[status] = bucket.get(status, 0) + 1
        if record.get("revisions"):
            counts["revision_detected"] += 1
        if (record.get("conversions") or {}).get("fingerprint"):
            counts["conversion_cached"] += 1
        else:
            counts["conversion_pending"] += 1
    counts["destinations"] = destinations
    return counts
