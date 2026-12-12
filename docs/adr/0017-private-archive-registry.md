# ADR 0017: Durable private archive registry (private GitHub repo)

- Status: Accepted
- Date: 2026-12-05
- Related: #51, ADR 0003, ADR 0010

## Implementation note (2026-12-07)

Implemented in `private_archive.py` with CLI boundary `apt_cron.py --archive-private`
and `--archive-private-dry-run`. Two deliberate narrowings of the design below:

- The registry is a local protected JSON file (`APT_ARCHIVE_REGISTRY_PATH`, Compose
  volume `archive_state`), not a Git remote. Syncing it to the private repository is
  an operator step and is not implemented, so the optimistic-concurrency Git
  protocol below does not apply to the running code yet.
- Only the digest-derived transfer engine is implemented: register, per-file upload
  status, verification status and retry of unresolved files. `rclone rcat`
  overwrites, so the digest path plus the pre-write size check remain the conflict
  guard.

Verified against rclone 1.76.0 with local backends: both destinations, completion
marker, idempotent rerun without any write, and conflict abort without overwrite.
Dropbox and Google Workspace remain unverified until OAuth tokens exist.

## Context

The archive backfill publishes to Telegram and the committed `public/index.*`. A separate private surface is needed to track operator-side copies of the official PDF and attachments in Dropbox/Google Drive without re-publishing to Telegram. Attachments are fetched into memory and never written to disk (ADR 0010), and GitHub Actions deletes its runner temp directory, so a durable registry of pending destinations and hashes must live outside both. The public GitHub Actions publisher does not access this registry.

## Decision

The registry lives in a private GitHub repository owned by the operator:

- Location: private GitHub repo, e.g. `darkrei08/apt-cron-albo-pretorio-archive-registry`.
- Env: `APT_ARCHIVE_REGISTRY_REPO` (default above), `APT_ARCHIVE_REGISTRY_BRANCH` (default `main`).
- File: `registry.json` at repo root.
- Access is operator-side only via `gh` CLI / GitHub API with a PAT stored only on the protected host (ADR 0003); never committed, logged, or placed in the public publisher's Actions secrets.
- Written as a single JSON file `registry.json` on a dedicated branch (normally `main`), with one commit per update so Git history is the audit trail.
- Updates use optimistic concurrency: fetch the current branch, compare the expected blob/branch identity, and retry a bounded number of times on a conflict. Never force-push and never treat a stale local copy as authoritative.
- The registry contains metadata, hashes and per-destination status only. It never contains document bytes, tokens, chat IDs or rclone configuration.

## Secret-source contract

The operator-side archive selects exactly one secret source per run:

- `infisical-env`: invoke the archive through `infisical run` with explicit
  `--projectId`, `--env` and `--path`; inject rclone remote options through
  `RCLONE_CONFIG_<REMOTE>_<OPTION>` variables.
- `rclone-config`: use an explicit protected local config-file path. The path is
  configuration, not a secret; the file must stay outside the repository and have
  operator-only permissions.

Missing or ambiguous source configuration fails closed. Infisical Universal Auth
client secrets stay on the protected operator host. The registry never stores an
Infisical token, client secret, rclone config, or provider credential. The archive
must not export Infisical secrets to a temporary config file.

Official probe and exact source URLs: `docs/validation/private-archive-secret-rclone-probe-2026-12-05.md`.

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
      "relative_notice_path": "2026/Delibera_del_Direttore_Generale/257/notice-id=797505",
      "files": [
        {"path": "data/source/atto.pdf", "source_url": "...", "sha256": "...", "size": 123,
         "status": "available|missing|fetch-error|oversize"}
      ],
      "destinations": {
        "dropbox": {
          "remote": "dropbox_archive",
          "root": "APT-Basilicata",
          "status": "pending|partial|verified|conflict|access-error",
          "files": {
            "data/source/atto.pdf": {"status": "pending|uploaded|verified|conflict|access-error", "remote_id": null}
          },
          "last_attempt": null,
          "last_error": null
        },
        "drive": {
          "remote": "drive_archive",
          "root": "APT-Basilicata",
          "status": "pending|partial|verified|conflict|access-error",
          "files": {},
          "last_attempt": null,
          "last_error": null
        }
      }
    }
  }
}
```

## Operations

- `register(notice, fingerprint, files, destinations)`: upsert the manifest and add only new destination/file pairs as `pending`; preserve an existing `verified` record when the path and digest are unchanged.
- `mark_uploaded(notice, destination, file, when)`: set only that destination/file pair to `uploaded` and record any provider object ID.
- `verify(notice, destination)`: verify the complete expected inventory for that destination, including paths, sizes and digests where the backend exposes them; set `verified` only when all required files match, otherwise `partial` or an explicit access error.
- `pending()`: return every destination/file pair not `verified`, plus source files with `missing`, `fetch-error` or `oversize` status.

## Resumption

A run reads the registry plus the destination listing. Verified files are skipped; pending or mismatched files are re-sent. No Telegram message is ever sent by the archive path.

## Conflict handling

- A local single-writer lock is required for the operator process. Cross-client
  locking is not provided by rclone and external writers are unsupported.
- Content is written below a digest-derived version directory. A stable path is
  never used as the upload target for content bytes.
- Before writing, compare the destination listing against the manifest. A file
  present with a different hash aborts the destination; no overwrite.
- `rclone rcat` overwrites an existing remote file, so it is safe here only for a
  new digest-derived path. Its overwrite behavior is not a lock.
- rclone's `--immutable` flag, where supported by the selected command, is a
  best-effort mismatch guard, not a concurrency lock. The manifest + pre-write
  check is the real guard for cooperative writers.
- No atomic-create, WORM or legal-retention guarantee is claimed.

## Proposed CLI boundary

These names are design placeholders, not current entry points. Implementation must add and test them before this ADR can move beyond Proposed:

- `--archive-private`: live operator-side run, requires an explicit confirmation flag.
- `--archive-private-dry-run`: scratch state, reports eligible notices and pending files, sends nothing and commits nothing.
- `--archive-private-verify`: verify only, no transfer.

## Consequences

- Blocks 1 and 3 remain: attachment staging without disk (ADR 0018) and concurrent-overwrite verification still need implementation and tests; per-destination state is now explicit in this design.
- #51 stays open without `ready-for-agent` until the package handoff, registry concurrency, provider behavior and negative test protocol are resolved.
