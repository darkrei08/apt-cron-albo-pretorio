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
import unicodedata
from datetime import datetime, timezone
from pathlib import Path

RCLONE_TIMEOUT = 600
DOCUMENT_MAX_BYTES = 50 * 1024 * 1024
COMPLETION_MARKER = ".archive-complete.json"


def _sha256(content):
    return hashlib.sha256(content).hexdigest()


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


class AccessError(RuntimeError):
    """Listing or read failure: the remote state is unknown, so nothing may be written."""


class UploadError(RuntimeError):
    """A write failed; the file stays pending and the next run retries it."""


def build_manifest(notice, fingerprint, documents):
    """Digest-derived package path plus one inventory row per document."""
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
        seen = used.get(name, 0)
        used[name] = seen + 1
        if seen:
            name = f"{index + 1}-{name}"
        path = f"data/source/{name}"
        files.append(
            {
                "path": path,
                "source_url": document.get("source_url"),
                "sha256": _sha256(content),
                "size": len(content),
            }
        )
        contents[path] = content

    inventory = json.dumps(
        [[file["path"], file["sha256"], file["size"]] for file in files],
        sort_keys=True,
        separators=(",", ":"),
    )
    digest = _sha256(inventory.encode("utf-8"))
    package_path = "/".join(
        [
            _safe_component(notice.get("year"), "unknown-year"),
            _safe_component(notice.get("category"), "unknown-type"),
            _safe_component(notice.get("number"), "unknown-number"),
            f"notice-id={_safe_component(notice.get('id'), 'unknown')}",
            "sha256",
            digest,
        ]
    )
    return {
        "manifest_digest": digest,
        "package_path": package_path,
        "notice_fingerprint": fingerprint,
        "files": files,
        "contents": contents,
    }


@contextlib.contextmanager
def single_writer(lock_path):
    """Local single-writer guard. Cross-client locking is out of scope (ADR 0018)."""
    lock_path = Path(lock_path)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    handle = open(lock_path, "a+")
    try:
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise RuntimeError(f"another archive process holds {lock_path}") from None
        yield
    finally:
        handle.close()


def _text(value):
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    return str(value or "")


def _absent(stderr):
    lowered = stderr.lower()
    return "not found" in lowered or "does not exist" in lowered


class PrivateArchive:
    def __init__(self, registry_path, lock_path, destinations, runner=None):
        self.registry_path = Path(registry_path)
        self.lock_path = Path(lock_path)
        self.destinations = list(destinations)
        self.runner = runner or self._run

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
        result = self.runner(["rclone", "cat", target], timeout=RCLONE_TIMEOUT)
        if result.returncode != 0:
            raise AccessError(f"rclone cat failed for {target}: {_text(result.stderr).strip()}")
        stdout = result.stdout
        return stdout.encode() if isinstance(stdout, str) else stdout

    def _rcat(self, target, content):
        result = self.runner(["rclone", "rcat", target], input=content, timeout=RCLONE_TIMEOUT)
        if result.returncode != 0:
            raise UploadError(
                f"rclone rcat failed for {target}: {_text(result.stderr).strip()}"
            )

    def _upload_missing(self, destination, manifest, record):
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
            if existing is None:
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

    def _verify(self, destination, manifest, record):
        for file in manifest["files"]:
            path = file["path"]
            target = self.target_for(destination, f"{manifest['package_path']}/{path}")
            remote = self._cat(target)
            if len(remote) != file["size"] or _sha256(remote) != file["sha256"]:
                record["status"] = "partial"
                record["files"][path] = {"status": "pending", "remote_id": None}
                record["last_error"] = f"verification mismatch for {path}"
                return False
            record["files"][path] = {"status": "verified", "remote_id": None}
        return True

    def _write_marker(self, destination, manifest, record):
        marker = {
            "manifest_digest": manifest["manifest_digest"],
            "notice_fingerprint": manifest["notice_fingerprint"],
            "files": [
                {"path": file["path"], "sha256": file["sha256"], "size": file["size"]}
                for file in manifest["files"]
            ],
        }
        body = json.dumps(marker, sort_keys=True, indent=2).encode("utf-8") + b"\n"
        target = self.target_for(
            destination, f"{manifest['package_path']}/{COMPLETION_MARKER}"
        )
        try:
            if self._cat(target) == body:
                return
        except AccessError:
            pass
        self._rcat(target, body)
        if self._cat(target) != body:
            raise UploadError(f"completion marker did not round-trip at {target}")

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
        if not self.registry_path.exists():
            return {"version": 1, "notices": {}}
        registry = json.loads(self.registry_path.read_text(encoding="utf-8"))
        if not isinstance(registry, dict) or not isinstance(registry.get("notices"), dict):
            raise RuntimeError("registry file is malformed")
        registry.setdefault("version", 1)
        return registry

    def save_registry(self, registry):
        self.registry_path.parent.mkdir(parents=True, exist_ok=True)
        handle = tempfile.NamedTemporaryFile(
            "w", encoding="utf-8", dir=self.registry_path.parent, delete=False
        )
        try:
            with handle:
                json.dump(registry, handle, sort_keys=True, indent=2)
                handle.write("\n")
            os.replace(handle.name, self.registry_path)
        except Exception:
            Path(handle.name).unlink(missing_ok=True)
            raise

    def stage_notice(self, notice, fingerprint, documents):
        """Archive one notice to every destination. No Telegram message is ever sent here."""
        manifest = build_manifest(notice, fingerprint, documents)

        with single_writer(self.lock_path):
            registry = self.load_registry()
            key = str(notice.get("id") or fingerprint)
            entry = registry["notices"].setdefault(key, {})
            entry.update(
                {
                    "notice_id": str(notice.get("id") or ""),
                    "fingerprint": fingerprint,
                    "manifest_digest": manifest["manifest_digest"],
                    "package_path": manifest["package_path"],
                    "files": [
                        {
                            "path": f"{manifest['package_path']}/{file['path']}",
                            "source_url": file["source_url"],
                            "sha256": file["sha256"],
                            "size": file["size"],
                            "status": "available",
                        }
                        for file in manifest["files"]
                    ],
                }
            )
            entry.setdefault("destinations", {})
            self.save_registry(registry)

            results = {}
            for destination in self.destinations:
                record = self.transfer(destination, manifest)
                results[destination["name"]] = record
                entry["destinations"][destination["name"]] = record
                self.save_registry(registry)

        return {
            "ok": all(record["status"] == "verified" for record in results.values()),
            "manifest_digest": manifest["manifest_digest"],
            "package_path": manifest["package_path"],
            "destinations": results,
        }
