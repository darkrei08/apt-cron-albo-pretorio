# ADR 0018: In-memory staging for private archive (no disk)

- Status: Proposed
- Date: 2026-12-05
- Related: #51, ADR 0010, ADR 0017

## Context

ADR 0010 fetches PDFs and attachments into memory and posts them via multipart; no bytes are written to disk. The private archive (ADR 0017) must move the same bytes to a remote (Dropbox/Google Drive) without violating that rule and without staging on the runner temp directory (which GitHub Actions deletes). This is a proposed operator-side transport design; no rclone integration exists in the repository yet.

## Decision

Feed bytes to rclone through stdin using `rclone rcat`, one file per invocation. No temporary file, FIFO, or disk staging is created.

## Flow per notice

1. Fetch each file's bytes into memory (existing fetch, 20s timeout, 50 MB bound, ADR 0010).
2. Compute SHA-256 and size; record in the manifest (ADR 0017).
3. Pre-write check: list the exact expected remote inventory and inspect existing objects. If an existing object has a different size or digest, abort that destination without overwriting. A listing failure is an access error, not proof that the object is absent.
4. Feed the exact bytes to `rclone rcat <remote>:<dest>/<filename>` through stdin. Pin and test the rclone version before relying on optional flags; `--immutable` is only a best-effort guard when the selected `rcat` command accepts it, never a lock.
5. After all files, verify the complete inventory: use `rclone check` when the backend exposes a usable hash, otherwise download each remote object and compute SHA-256 and size locally. `rclone hashsum SHA256` is an optional optimization, not a universal backend contract. Mark `verified` only on full match; otherwise mark `partial` or access-error and retry only the unresolved files next run.

## Concurrency

- The registry update uses the optimistic-concurrency protocol in ADR 0017; the remote transfer still has no cross-client lock.
- The pre-write inventory check is the real conflict guard; a mismatch aborts instead of overwriting.
- `--immutable` does not prevent two runs from creating the same path and does not provide WORM semantics.
- No WORM guarantee is claimed.

## Error handling

- A failed `rcat` leaves the file `pending`; the next run retries it.
- A partial run (some files uploaded) sets status `partial`; already-uploaded matching files are skipped on retry.
- No Telegram message is ever sent by this path.

## Consequences

- Block 3 (concurrency tests) remains open and must be implemented before `ready-for-agent`.
- rclone must be installed on the operator's host; the exact version and supported `rcat`/hash flags must be pinned and verified before implementation. Dropbox and Drive behavior remains unverified until isolated integration tests run.
