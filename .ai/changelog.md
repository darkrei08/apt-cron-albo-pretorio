# Change & refactor log

> Notable changes and refactors, newest first. This is memory, not a release
> changelog: capture *why* and *what to know next time*, not every commit.
> `aimem save "<title>" "<body>"` appends here.

## 2026-12-16 — Emergency consolidation and migration handoff

The development host is being replaced, so this session preserved state instead
of building features. Every unpushed ref now has a remote copy: a synthetic
anchor (`prestaged/recovery/reflog-anchor-20261216-151526`, 25 parents) carries
the commits that were reachable only from reflogs or dangling, and
`prestaged/recovery/main-wip-20261216-151526` carries the uncommitted main
worktree. Both stashes were already mirrored as `prestaged/stash/*` refs and
still exist locally.

The private archive registry turned out to be the one durable artefact with no
off-host copy: `dev-archive-runner-1` does not set `APT_ARCHIVE_STATE_BACKEND`,
so the default `local` backend keeps 761 notices in the `dev_archive_state`
Docker volume only. A gzip snapshot was uploaded to
`dropbox_archive:/Ced/Albo_Pretorio/_recovery/` and the remote digest was read
back with `rclone hashsum sha256 --download`.

`dev` was already in sync with `origin/dev` (`306bfe6`), CI and Quality are green
on `651b550`, and nothing was merged, closed or reset. `docs/operations/` now
holds `MIGRATION-HANDOFF.md` and `RECOVERY-MANIFEST.json`. The open blocker is
unchanged: 37 acts flipped from verified to conflict with "existing object
differs for README.pdf", which the deterministic-PDF fix does not retroactively
reconcile on the remote copies.

## 2026-12-12 — Deterministic converted PDF bytes (green GitHub CI)

CI on ef63b45 still failed 3 archive tests: `test_digest_path...`,
`test_failed_upload...`, `test_same_size_changed...`. Root cause was not
the guards — it was that converted `README.pdf` bytes embed volatile PDF
metadata dates (WeasyPrint/Pandoc stamp CreationDate/ModDate), so two
`build_manifest` calls in the same run produced different digests/sizes
and a re-stage saw "existing object differs". Local runs passed only by
timing luck (same-second renders). Fix: pin `SOURCE_DATE_EPOCH=0` for the
conversion subprocess and normalize CreationDate/ModDate in the produced
bytes (`_deterministic_pdf`), so converted outputs are byte-reproducible.
Verified: repeated `build_manifest` digests and `README.pdf` bytes
identical; full suite green in the full venv and in a bare venv
(simulation of a fitz-less runner: conversion tests skip instead of error).

## 2026-12-12 — Deterministic converted PDFs; fail-closed archive reads (ADR 0018)

Two rounds of gate/CI findings on ef63b45, all fixed:

1. Converted `README.pdf` bytes embedded volatile CreationDate/ModDate, so
   repeated `build_manifest` calls produced different digests/sizes and a
   re-stage hit "existing object differs" (3 CI failures, masked locally
   by same-second timing). Fixed by pinning `SOURCE_DATE_EPOCH=0` and
   normalizing both dates in the produced bytes.
2. ADR 0018 pre-write check: when no native hash was available,
   `_existing_matches` returned False and upload overwrote a same-size
   object unchecked. It now falls back to a `cat` readback comparison.
3. `_write_meta` caught every access error from `_cat` and uploaded anyway.
   `_cat` now distinguishes confirmed absence (`FileNotFoundError`) from
   unknown state (`AccessError`); unknown state fails closed with
   `UploadError` and nothing is written.
4. ADR 0018 conversion amendment recorded; stale "proposed / Block 3 open"
   wording aligned with the implemented state.

Verified: 216 tests OK in the full venv and in a bare fitz-less venv
(6 skipped, no errors); repeated `build_manifest` digests identical.

## 2026-12-12 — Never overwrite source README.md; case-insensitive collisions; green CI

Review round 3, three blocking findings on 0bb8701:

1. A source attachment named `README.md` was overwritten by the generated
   sheet in `_write_meta` (written after upload+verify, same target). The
   sheet now owns `README.md` only when no source document does; the
   source bytes stay byte-identical on the remote (FakeRclone-proven,
   `test_source_readme_md_is_never_overwritten_by_sheet`).
2. Case-insensitive `<stem>.md` collisions (`Allegato.pdf` + `allegato.md`,
   `allegato.MD`) generated a second `.md`. The check now lowercases both
   the generated name and the source set (and the already-generated set);
   one `.md` per stem, source preserved.
3. CI red on 0bb8701: the new archive tests imported `fitz` unguarded, so
   fitz-less CI errored 4x and 3 assertions failed. Tests are now guarded
   with `skipUnless(HAS_FITZ)` like `test_convert.py`, and both `ci.yml`
   and `quality.yml` install pandoc/tesseract + `requirements-convert.txt`
   so the conversion tests actually run in CI. Verified both ways: bare
   venv (no fitz): 216 OK (skipped=6); full venv: 216 OK.

## 2026-12-12 — Fix missing README.pdf and attachment conversion

Root `README.md` was never converted: `tools/convert.py` only walked
`input/**` (an empty dir with `.gitkeep`), so `python3 tools/convert.py`
reported `md2pdf=0 ... errors=0` and no `output/pdf/README.pdf` was ever
produced; the `convert.yml` push trigger also only watched `input/**`.
Attachment PDFs placed under `input/<atto>/` were in principle covered by
pdf2md but had no test. Fixed: default layout (`--input input`) now also
converts repo-root `README.md` -> `output/pdf/README.pdf` with Pandoc
`--resource-path` (input + source dir + repo root) so referenced images
resolve; idempotency switched from mtime to a SHA-256 sidecar
(`<output>.sha256`) which a fresh CI checkout cannot fool; workflow push
paths now include `README.md`, `tools/convert.py` and itself. Generated
`output/pdf/README.pdf` (20 pages, extractable text verified with
PyMuPDF) and added `tests/test_convert.py` (root README inclusion, hash
skip, stale-mtime reconvert, missing-sidecar reconvert, fixtures guard,
resource-path, attachment PDF -> Markdown). Full suite: 209 tests OK.
Out of scope: per-act Ced folders are still produced by `private_archive.py`
(`README.md` only, no server-side PDF) — that remains GitHub-Actions-only;
no live Ced/Dropbox/Drive write was performed.

## 2026-12-12 — Per-act conversion inside the private archive

`private_archive.build_manifest` now also produces (conversion scratch
in a deleted TemporaryDirectory, ADR 0018 conversion amendment): `README.pdf` (Pandoc+WeasyPrint engine
via `tools/convert.py`) and `<stem>.md` for every real `%PDF` attachment
(PyMuPDF text layer, Docling/Tesseract OCR path when available). Both join
`files`/`contents`, so `_upload_missing` uploads them and `_verify`
checks them like source documents; non-PDF attachments keep raw bytes only
and conversion is best-effort (`conversion_notes` in the manifest, upload
never blocked). `Dockerfile.archive` installs `pandoc` + `weasyprint` +
`pymupdf` and copies `tools/convert.py`; README.md at repo root is still
converted by the GitHub Actions workflow to `output/pdf/README.pdf`
(committed). Verified: `stage_notice` with a real PDF writes `README.pdf`
(%PDF) and `allegato.md` to both destinations; full suite 211 tests OK.

## 2026-12-12 — Fix conversion collisions and archive Docker build (review round 2)

Two blocking review findings on c3d4f13, both fixed and tested:

1. Name collisions: a source attachment named `README.pdf` (or a source
   `<stem>.md` next to `<stem>.pdf`) was overwritten by the generated file
   with duplicate `files` entries — upload would destroy the source bytes.
   `_convert_act` now checks generated names (`README.pdf`, `<stem>.md`)
   against source paths and skips with a `collision` note; source bytes
   are always preserved. Added tests for both collisions.
2. `Dockerfile.archive` was unbuildable on Alpine (PyMuPDF has no musl
   wheel; pip fell back to an sdist needing a compiler). Base is now
   `python:3.13-slim-bookworm` with pandoc, tesseract (ita+eng),
   WeasyPrint's pango/harfbuzz/font libs; verified with a real
   `docker build` (exit 0) and an in-image `build_manifest` run producing
   `%PDF` README.pdf.

Minors also fixed: the per-act `README.md` now lists converted outputs
(`README.pdf`, `<stem>.md`) in "Documenti salvati" (sheet rebuilt and
re-rendered after conversion so .md/.pdf agree), and `conversion_notes`
plus `readme_pdf_sha256` now enter the remote marker/manifest written by
`_write_meta`. Full suite: 214 tests OK.
## 2026-12-07 — Implement the in-memory private archive transfer

Added `private_archive.py` and the `--archive-private` / `--archive-private-dry-run`
CLI boundary so official document bytes move from memory to Dropbox and Google Drive
through `rclone rcat` with no disk staging. The engine derives a `sha256/<digest>`
package path from the notice identity plus the content inventory, takes a local
`flock` single-writer lock, pre-checks each remote object's size, uploads only what
is missing, reads every object back for size and SHA-256 comparison, and writes one
`.archive-complete.json` marker per destination only after full verification.
Conflict, partial and access errors are recorded per destination in a JSON registry
and retried selectively.

Added `Dockerfile.archive` (python 3.13 + rclone 1.76.0 + Infisical CLI 0.45.19) and
the `archive-runner` Compose service on the `private-archive` profile, plus
`scripts/archive-entrypoint.sh` which injects Infisical secrets when
`INFISICAL_TOKEN` and `INFISICAL_PROJECT_ID` are present and otherwise uses the
`RCLONE_CONFIG_*` values already in the environment.

Verified: 190 unit tests PASS; Compose config PASS; Infisical v0.167.23 healthy with
`/api/status` returning `Ok`; image build with both pinned binaries; real rclone
1.76.0 against `:local:` backends proving both destinations verified, an idempotent
rerun with zero writes, and a conflicting object aborting one destination without
overwrite; the CLI reaching the self-hosted instance over `archive-control` and
returning a real 403 for an invalid token. Real Dropbox/Google OAuth tokens remain
operator input, so no cloud transfer was performed.

## 2026-12-05 — Add zero-to-smoke private archive runbook

Expanded `README.md` with the exact operator commands for prerequisites, protected `.env.archive`, Infisical key generation, Compose startup with health wait, project/path and Universal Auth setup, Dropbox/Google Drive variable names, local smoke, production-shaped injection and safe shutdown. Verified README diff, full 180-test suite, shell syntax, Compose config and no hardcoded secret pattern. The README keeps real OAuth, `apt_cron.py` in-memory `rcat` integration and the private registry explicitly outside the verified production boundary.

## 2026-12-05 — Prepare isolated Infisical and rclone Compose stack

Added `docker-compose.archive.yml` separate from n8n with pinned Infisical `v0.167.23`, PostgreSQL 16, Redis 7 and a transfer profile using rclone 1.76.0. Added the ignored `.env.archive` template, two-remote transfer harness, digest-path validation, post-copy `rclone check --download`, runbook and non-production fixture. Local Compose config, shell syntax, 180 tests, both local rclone-shaped destinations and Infisical `/api/status` all passed; test containers, networks and volumes were removed. The stack is preparation only: `apt_cron.py` in-memory handoff, private registry updates, OAuth and real Dropbox/Google transfers remain blocked by issue #51.

## 2026-12-05 — Pin Infisical secret injection and rclone overwrite limits

Ran the orchestrated repository/research/safety review for issue #51. Verified the official Infisical platform and CLI repositories, `infisical run` and Universal Auth documentation, and rclone environment-variable, `rcat`, `copy` and `check` documentation. Recorded the result in `docs/validation/private-archive-secret-rclone-probe-2026-12-05.md` and updated ADR 0017/0018. The stable implementation contract now accepts exactly one secret source (Infisical environment injection or an explicit protected local rclone config), uses digest-derived version paths, requires a local single-writer lock and completion marker after verification, and treats provider listing/hash limitations as explicit errors. `rclone rcat` overwrites existing objects; no atomic-create, cross-client lock, WORM or legal-retention guarantee is claimed. No credentials, login, cloud transfer, Telegram send or provider integration test was performed. Issue #51 remains open and not `ready-for-agent`; the implementation gate still requires pinned rclone/provider tests and operator-supplied credentials.

## 2026-12-05 — Measure historical source completeness

Ran a credential-free read-only probe for issue #52: 752 notices across 8 pages, 752 unique IDs, complete RPAP fields in the snapshot, 0 attachment endpoint errors, and 44 downloadable PDFs. The source `otypeId` is numeric; `cntNaturaAttoLabel` is the human-readable type. Recorded evidence in `docs/validation/archive-completeness-probe-2026-12-05.md`. No live backfill or Telegram send.

## 2026-12-05 — Record private archive design after recovery audit

Recovered the 2026-12-05 15:57–16:01 Europe/Rome session at commit `963b9e9`, preserved its two untracked ADRs in Git stash, and moved the repaired design onto `docs/private-archive-design` from `origin/dev`. ADR 0017 now models independent Dropbox/Drive destination state and optimistic registry writes; ADR 0018 makes backend hash limitations and the `rclone rcat` contract explicit. No archive implementation or cloud transfer was performed.

## 2026-12-03 — Scope the Telegram ledger chain and fix attribution and dry-run writes

Addressed review findings on the #45/#46 chain. The core PR now records delivery IDs only: the export and archive-backfill CLI stayed in the archive PR, where the workflow consumes it. A new text fingerprint opens an empty delivery record instead of inheriting the previous PDF message IDs, so `public/telegram-index.json` keeps each PDF under the fingerprint that sent it. The archive dry-run seeds a scratch state under `$RUNNER_TEMP` and never creates or modifies `APT_STATE_PATH`, while still reporting accurate pending counts from the committed indexes. Seeding now prefers the Telegram index over generated-index inference: a delivered text fingerprint suppresses a duplicate text send, and a tracked notice retries the PDFs the ledger does not record, so an upload that failed after the index was rebuilt is not silently dropped. Live runs resync the checkout to the publisher branch tip after taking the `publish-acts` concurrency slot, so a queued run seeds from committed progress. The archive preview additionally reports pending PDF uploads. Verified 162 tests on the core branch and 179 on the archive branch, Python compilation, YAML parsing, the seed-step shell simulation for dry and live dispatch, a two-run git simulation of the queued-run resync on a shallow clone, including its push, and the archive report snippet.

## 2026-12-03 — Index Telegram message IDs for resumable archive publication

Added a committed delivery cross-index for successful text/PDF Telegram message IDs, separate from runner-local notice state. Manual archive Actions dispatch defaults to report-only, requires an exact confirmation for live sends, and exports partial delivery progress for retries. Historical IDs remain unknown; no messages are deleted. Verified 169 tests on host and Ubuntu 24.04, Python compilation, YAML parsing and GGA 2.10.1 PASS. The live Actions preview/backfill is not run yet.

## 2026-12-03 — Restore canonical Engram project identity

Replaced the scaffold placeholder in `.ai/manifest.yml` with `cron-albo-pretorio`, the project name confirmed by Engram. `aimem sync` then exported the repository memory cache. The generated cache is committed only after screening: it contains no prompts, credentials, email addresses, or numeric chat IDs.

