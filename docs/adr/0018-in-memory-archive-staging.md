# ADR 0018: In-memory staging for private archive (no disk)

- Status: Accepted
- Date: 2026-12-05
- Related: #51, ADR 0010, ADR 0017

## Implementation note (2026-12-07)

Implemented in `private_archive.py`: bytes never touch disk, `rclone rcat` receives
them on stdin, and one `.archive-complete.json` marker is written per destination
after the whole inventory verifies. The single-writer lock is `flock` on
`<registry>.lock`; a second process fails closed. Upload failures mark the
destination `partial`, verification mismatches mark it `partial`, listing or read
failures mark it `access-error`, and the next run retries only what is unresolved.

Verified with rclone 1.76.0 on `:local:` backends for both destinations: read-back
size and SHA-256 comparison, no write at all on an already-verified rerun, and a
conflicting pre-existing object aborting that destination without overwrite.
Dropbox and Google Workspace remain unverified until OAuth tokens exist.

## Conversion amendment (2026-12-12)

Per-act side outputs (`README.pdf`, `<stem>.md` for PDF attachments) are
produced by `tools/convert.py` inside `private_archive._convert_act`. That
converter is file-based (Pandoc/PyMuPDF), so conversion uses a
`TemporaryDirectory` scratch area, deleted before returning. This does not
change the transfer contract above: document bytes are still fed to
`rclone rcat` from stdin, no staged package directory is kept on disk, and
the scratch files never outlive the conversion call. The exception is
scoped to conversion scratch only.

## Context

ADR 0010 fetches PDFs and attachments into memory and posts them via multipart; no bytes are written to disk. The private archive (ADR 0017) must move the same bytes to a remote (Dropbox/Google Drive) without violating that rule and without staging on the runner temp directory (which GitHub Actions deletes). This ADR records the implemented in-memory `rcat` transport (the implementation was verified locally; see the implementation note above).

## Decision

Feed bytes to rclone through stdin using `rclone rcat`, one file per invocation. No temporary file, FIFO, or disk staging is created.

`rcat` targets only a new digest-derived version path. It must not target a
stable filename because the official command contract overwrites an existing
remote file. The archive uses either Infisical environment injection or an
explicit protected local rclone config, as defined by ADR 0017; it never writes
an Infisical-exported temporary config file.

## Flow per notice

1. Fetch each file's bytes into memory (existing fetch, 20s timeout, 50 MB bound, ADR 0010).
2. Compute SHA-256 and size; record in the manifest (ADR 0017).
3. Acquire the local single-writer lock. Cross-client locking is outside the
   guarantee of this ADR.
4. Pre-write check: list the exact expected remote inventory and inspect existing
   objects. If an existing object has a different size or digest, abort that
   destination without overwriting. A listing failure is an access error, not
   proof that the object is absent.
5. Feed the exact bytes to
   `rclone rcat <remote>:<digest-version>/<filename>` through stdin. Pin and
   test the rclone version before relying on optional flags; `--immutable`, where
   accepted, is only a best-effort mismatch guard, never a lock.
6. After all files, verify the complete inventory: use `rclone check` when the
   backend exposes a usable hash, otherwise stream each remote object back and
   compute SHA-256 and size in memory. `rclone hashsum SHA256` is an optional
   optimization, not a universal backend contract. Mark `verified` only on full
   match; otherwise mark `partial`, `conflict` or `access-error` and retry only
   the unresolved files next run.
7. Write a completion marker containing the manifest digest and complete file
   inventory only after every file verifies.

## Concurrency

- The registry update uses the optimistic-concurrency protocol in ADR 0017.
- A local single-writer lock prevents two cooperative archive processes on the
  same host from racing.
- Digest-derived version paths prevent different content versions from sharing
  an upload target. Two identical retries are idempotent by manifest digest.
- The pre-write inventory check remains mandatory; a mismatch aborts instead of
  overwriting.
- `rclone rcat` overwrites an existing remote file and does not provide a
  cross-client lock. No atomic-create or WORM semantics are claimed.

Replacement exception (2026-12-12): when a notice is re-staged with a new
fingerprint and the previous destination record is `verified`, a same-size
object with different bytes is the source republication case (live act
799164) and is replaced. Without that registry proof the pre-write check
still aborts as `conflict` and never overwrites.

## Error handling

- A failed `rcat` leaves the file `pending`; the next run retries it.
- A partial run (some files uploaded) sets status `partial`; already-uploaded matching files are skipped on retry.
- No Telegram message is ever sent by this path.

## Consequences

- Block 3 (single-writer, conflict and retry tests) is implemented; the suite covers it.
- rclone 1.76.0 is pinned in `Dockerfile.archive` and was verified against
  `:local:` backends (see implementation note). Dropbox and Drive behavior
  remains unverified until isolated integration tests run with real OAuth tokens.
- The procedure is not a WORM or legal-retention system. Provider-side versioning
  or retention must be configured separately if that guarantee is required.
