# Change & refactor log

> Notable changes and refactors, newest first. This is memory, not a release
> changelog: capture *why* and *what to know next time*, not every commit.
> `aimem save "<title>" "<body>"` appends here.

## 2026-12-03 — Scope the Telegram ledger chain and fix attribution and dry-run writes

Addressed review findings on the #45/#46 chain. The core PR now records delivery IDs only: the export and archive-backfill CLI stayed in the archive PR, where the workflow consumes it. A new text fingerprint opens an empty delivery record instead of inheriting the previous PDF message IDs, so `public/telegram-index.json` keeps each PDF under the fingerprint that sent it. The archive dry-run seeds a scratch state under `$RUNNER_TEMP` and never creates or modifies `APT_STATE_PATH`, while still reporting accurate pending counts from the committed indexes. Scheduled seeding now prefers the delivered text fingerprint from `public/telegram-index.json` over stale `public/index.json` membership, so a run that sent an update before a partial failure does not resend it. Verified 162 tests on the core branch and 173 on the archive branch, Python compilation, YAML parsing, and the seed-step shell simulation for dry and live dispatch.

## 2026-12-03 — Index Telegram message IDs for resumable archive publication

Added a committed delivery cross-index for successful text/PDF Telegram message IDs, separate from runner-local notice state. Manual archive Actions dispatch defaults to report-only, requires an exact confirmation for live sends, and exports partial delivery progress for retries. Historical IDs remain unknown; no messages are deleted. Verified 169 tests on host and Ubuntu 24.04, Python compilation, YAML parsing and GGA 2.10.1 PASS. The live Actions preview/backfill is not run yet.

## 2026-12-03 — Restore canonical Engram project identity

Replaced the scaffold placeholder in `.ai/manifest.yml` with `cron-albo-pretorio`, the project name confirmed by Engram. `aimem sync` then exported the repository memory cache. The generated cache is committed only after screening: it contains no prompts, credentials, email addresses, or numeric chat IDs.
