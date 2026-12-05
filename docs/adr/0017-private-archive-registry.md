# ADR 0017: Durable private archive registry (private GitHub repo)

- Status: Proposed
- Date: 2026-04-29
- Related: #51, ADR 0003, ADR 0010

## Context

The archive backfill publishes to Telegram and the committed `public/index.*`. A separate private surface is needed to store the official PDF and attachments in Dropbox/Google Drive without re-publishing to Telegram. Attachments are fetched into memory and never written to disk (ADR 0010), and GitHub Actions deletes its runner temp directory, so a durable registry of pending destinations and hashes must live outside both.

## Decision

The registry lives in a private GitHub repository owned by the operator:

- Location: private GitHub repo, e.g. `darkrei08/apt-cron-albo-pretorio-archive-registry`.
- Env: `APT_ARCHIVE_REGISTRY_REPO` (default above), `APT_ARCHIVE_REGISTRY_BRANCH` (default `main`).
- File: `registry.json` at repo root.
- Access via `gh` CLI / GitHub API with a PAT stored only on the operator's host (ADR 0003); never committed, never in Actions secrets for the public pipeline.
- Written as a single JSON file `registry.json` on a dedicated branch (e.g. `main`), updated with a commit per run so history is the audit trail.
- Never logged; only the commit SHA is recorded in local run output.

## Schema

```json
{
  "version": 1,
  "notices": {
    "<notice_key>": {
      "notice_id": "797505",
      "fingerprint": "d107f8f9...",
      "rpap_year": "2026",
      "act_type": "Delibera_del_Direttore_Generale",
      "rpap_number": "257",
      "destination_path": "APT-Basilicata-Albo-Pretorio/2026/Delibera_del_Direttore_Generale/257/notice-id=797505",
      "files": [
        {"name": "atto.pdf", "source_url": "...", "sha256": "...", "size": 123,
         "status": "pending|uploaded|verified", "uploaded_at": null}
      ],
      "status": "pending|partial|verified",
      "last_attempt": null,
      "last_error": null
    }
  }
}
```

## Operations

- `register(notice, fingerprint, files)`: upsert entry, all files `pending`, status `pending`.
- `mark_uploaded(notice, file, sha256, when)`: set file status `uploaded`.
- `verify(notice)`: re-list destination, compare sha256 and size; set `verified` only if all match, else `partial`.
- `pending()`: notices/files not `verified`.

## Resumption

A run reads the registry plus the destination listing. Verified files are skipped; pending or mismatched files are re-sent. No Telegram message is ever sent by the archive path.

## Conflict handling

- Before writing, compare the destination listing against the manifest. A file present with a different hash aborts the run; no overwrite.
- `rclone copy --immutable` is a best-effort guard, not a concurrency lock. The manifest + pre-write check is the real guard.
- No WORM guarantee is claimed.

## CLI

- `--archive-private`: live run, requires explicit confirmation flag.
- `--archive-private-dry-run`: scratch state under runner temp, reports eligible notices and pending files, sends nothing, commits nothing.
- `--archive-private-verify`: verify only, no transfer.

## Consequences

- Blocks 1 and 3 remain: attachment staging without disk (ADR 0010) and concurrent-overwrite verification still need implementation and tests.
- #51 stays open without `ready-for-agent` until all three blocks resolve.
