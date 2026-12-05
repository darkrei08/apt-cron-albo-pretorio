# ADR 0018: In-memory staging for private archive (no disk)

- Status: Proposed
- Date: 2026-04-29
- Related: #51, ADR 0010, ADR 0017

## Context

ADR 0010 fetches PDFs and attachments into memory and posts them via multipart; no bytes are written to disk. The private archive (ADR 0017) must move the same bytes to a remote (Dropbox/Google Drive) without violating that rule and without staging on the runner temp directory (which GitHub Actions deletes).

## Decision

Feed bytes to rclone through stdin using `rclone rcat`, one file per invocation. No temporary file, FIFO, or disk staging is created.

## Flow per notice

1. Fetch each file's bytes into memory (existing fetch, 20s timeout, 50 MB bound, ADR 0010).
2. Compute SHA-256 and size; record in the manifest (ADR 0017).
3. Pre-write check: `rclone lsf <remote>:<dest>`; if the target file exists with a different hash, abort the run (conflict).
4. `rclone rcat <remote>:<dest>/<filename>` with bytes on stdin. Use `--immutable` as a best-effort guard (not a lock).
5. After all files, verify: `rclone hashsum SHA256 <remote>:<dest>` and compare each hash/size to the manifest. Mark `verified` only on full match; else `partial` and retry pending files next run.

## Concurrency

- `--immutable` prevents overwriting an existing identical path but does not prevent two runs from creating the same path.
- The pre-write listing check (step 3) is the real guard; a mismatch aborts instead of overwriting.
- No WORM guarantee is claimed.

## Error handling

- A failed `rcat` leaves the file `pending`; the next run retries it.
- A partial run (some files uploaded) sets status `partial`; already-uploaded matching files are skipped on retry.
- No Telegram message is ever sent by this path.

## Consequences

- Block 3 (concurrency tests) remains open and must be implemented before `ready-for-agent`.
- rclone must be installed on the operator's host; version pinned in docs.
