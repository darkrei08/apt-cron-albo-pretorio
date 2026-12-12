# Problems & solutions

## rclone `rcat` needs the on-the-fly backend syntax in local tests

- **Symptom:** A local verification run failed with `nothing to read from standard input` and then `didn't find section in config file ("local")`.
- **Cause:** `local:/path` is parsed as a *remote* named `local` that must exist in `rclone.conf`. The built-in local backend on the fly is `:local:/path`.
- **Fix:** Use `:local:` as the remote name in local verification; real Dropbox/Drive remotes keep their configured names.
- **Learned:** A fake runner that assumes the command contract hides exactly this class of error, so the engine was also verified against real rclone 1.76.0 in Docker.

## A runbook must distinguish local proof from production readiness

- **Symptom:** A working Compose healthcheck and local rclone smoke can be mistaken for a production Dropbox/Google archive.
- **Cause:** The current transfer service uses a mounted package directory; it does not yet receive `apt_cron.py`'s in-memory bytes or update the private registry.
- **Fix:** Document separate commands for local smoke and production-shaped Infisical injection, and state that OAuth, `rcat` integration, registry recovery and provider tests remain gates.
- **Learned:** Operational documentation must show the exact next command while refusing an unsupported production claim.

## Compose must separate Infisical control state from transfer egress

- **Symptom:** A single internal Docker network would isolate rclone from Dropbox and Google Drive, while exposing database/cache services would weaken the boundary.
- **Cause:** Infisical needs private PostgreSQL/Redis connectivity; the transfer service needs outbound provider access.
- **Fix:** Use an internal `archive-control` network for Infisical, PostgreSQL and Redis; attach Infisical to a separate `archive-egress` network and attach only the transfer profile to egress. Bind the Infisical API to loopback.
- **Learned:** Compose topology must express the secret/control boundary and provider egress separately. A local health proof is not a cloud transfer proof.

## rclone `rcat` is overwrite-capable and Infisical config export is unsafe

- **Symptom:** The archive design assumed that an in-memory `rcat` handoff plus `--immutable` could protect a stable remote path.
- **Cause:** Official rclone documentation states that `rcat` overwrites an existing remote file; `--immutable` is not a cross-client lock. Infisical can inject secrets into a child process, but exporting them to a temporary config file would violate the no-disk secret boundary.
- **Fix:** Use exactly one secret source per run: `infisical run` with `RCLONE_CONFIG_<REMOTE>_<OPTION>` variables, or an explicit protected local config file. Upload only to digest-derived version paths behind a local single-writer lock, verify the complete package, then write a completion marker.
- **Learned:** The protocol must state its limits: no atomic remote create, no cross-client lock, no WORM/legal-retention guarantee. Provider-specific integration tests and conflict/retry tests remain required before implementation.

> A running log of non-obvious problems encountered and how they were solved.
> Future-you (and the agent) will search this before re-debugging.

## Source act type is not the numeric `otypeId`

- **Symptom:** The archive specification used `otypeId` as if it directly supplied a folder label such as `Delibera_del_Direttore_Generale`.
- **Cause:** The current source returns `otypeId=6500` and the human-readable value in `cntNaturaAttoLabel`.
- **Fix:** Record the mismatch as an open design gate in issue #51 and the #52 validation evidence; implementation must sanitize the source label or use a verified ID-to-label mapping.
- **Learned:** Numeric identifiers and display labels must not be conflated in archive paths without a tested mapping.

## Recovery found design documents on an unrelated branch

- **Symptom:** The recovered session left ADR 0017 and ADR 0018 untracked on `ci/archive-preview-artifact`, while the repository's current integration point was `origin/dev`.
- **Cause:** The session resumed in the old archive-preview worktree instead of creating a feature branch from the current `dev` tip.
- **Fix:** Preserved the original files in a recovery stash, preserved the repaired files in a second stash, and committed the repaired ADRs on `docs/private-archive-design` from `origin/dev`.
- **Learned:** Recovery checkpoints must include branch identity and untracked files; design changes should not be committed to a stale or unrelated feature branch.

## Proposed archive design overclaimed backend verification

- **Symptom:** The first ADR drafts used one status for multiple destinations and required `rclone hashsum SHA256`, although Dropbox/Drive hash support and `rclone` availability were unverified.
- **Cause:** The design treated a common rclone path as a universal backend contract.
- **Fix:** Track each destination independently, treat listing failures as access errors, make SHA-256 download verification the portable fallback, and keep `rclone --immutable` explicitly non-WORM.
- **Learned:** A proposed cloud protocol must separate manifest integrity, provider capabilities, remote access errors and concurrency guarantees before implementation.

## Archive preview skipped creation of its temporary report directory
- **Symptom:** Manual archive dry-run redirected statistics to a path whose parent directory was created only by the skipped index-copy step.
- **Cause:** Report-only archive dispatch intentionally skips the current-index report setup.
- **Fix:** Create the temporary report directory unconditionally while seeding state.
- **Learned:** Do not rely on setup side effects from steps skipped by an Actions condition; test each dispatch path independently.

## A rebuilt generated index hid a PDF that never reached Telegram
- **Symptom:** After a run sent the text and failed one PDF, the run still rewrote `public/index.json`. The next scheduled run retried nothing: it reseeded `sent_documents` from the index and treated the failed PDF as delivered.
- **Cause:** `state_from_index()` inferred delivery from index membership for every notice, including notices the Telegram index already tracked, where the ledger is the real evidence.
- **Fix:** For a notice present in `public/telegram-index.json`, its index-inferred URLs are dropped and only ledger-recorded PDFs count as delivered, so missing URLs stay pending. Notices without a ledger entry keep the inferred value.
- **Learned:** Two sources can describe the same delivery; the one written per successful send must win over the one rebuilt per run.

## A queued live run seeded from the commit it was queued on
- **Symptom:** Runs are serialized by the `publish-acts` concurrency group, but `actions/checkout` checks out the triggering SHA. A live run queued before another publisher pushed its cross-index seeded from the old ledger and could resend messages, then fail its push.
- **Cause:** Nothing refreshed the checkout after the concurrency slot was acquired.
- **Fix:** A live-only step fetches `$GITHUB_REF_NAME` and resets to `FETCH_HEAD` before seeding, so both the seed and the commit use the current publisher branch tip.
- **Learned:** Concurrency serializes execution, not the state a job starts from; a queued job must re-read the leader's output after taking the slot.

## A stale generated index made a scheduled run resend delivered text
- **Symptom:** After a run sent an updated notice and aborted on a later one, the next scheduled run sent the same updated text again even though `public/telegram-index.json` already had its `message_id`.
- **Cause:** `state_from_index()` copied `telegram_messages` and `sent_documents` from the Telegram index but kept `sent_messages` inferred from the stale `public/index.json`, so the delivered fingerprint never reached the publisher.
- **Fix:** The delivered text fingerprint from the Telegram index now overrides generated-index membership in `sent_messages`; notices without a text ID keep the index-derived value.
- **Learned:** `public/index.json` is rebuilt only at the end of a successful run, so it lags a send that a partial failure already recorded. Delivery evidence must win over index membership.

## A report-only archive run still wrote the delivery state path
- **Symptom:** The manual archive dry-run created and seeded `APT_STATE_PATH` before the read-only publisher ran, so a report-only dispatch mutated the state file that live delivery uses.
- **Cause:** The seed step always targeted `$APT_STATE_PATH`, independent of `DRY_RUN`.
- **Fix:** With `DRY_RUN=true` the seed writes `$RUNNER_TEMP/apt-cron-dry-run/notices.json` and exports `APT_STATE_PATH` through `$GITHUB_ENV`; nothing is exported or committed, so counts stay accurate and delivery state stays untouched.
- **Learned:** A read-only mode must gate every write in the job, not only the publisher; seeding is a write.

## A new text fingerprint inherited the earlier PDF message IDs
- **Symptom:** After a notice text changed, the new `telegram_messages` record listed PDF `message_id` values that had been sent under the previous fingerprint.
- **Cause:** `record_telegram_message()` copied the `documents` map of every earlier delivery into the new text record instead of opening an empty one.
- **Fix:** A text send appends a record with no documents; each PDF ID stays with the delivery that uploaded it.
- **Learned:** The cross-index is a send log keyed by notice and fingerprint, not a per-notice snapshot; merging records for convenience breaks that contract.

## `aimem sync` exported under a placeholder project name
- **Symptom:** `aimem sync` targeted `_engram_project_` and produced no repository chunks.
- **Cause:** `.ai/manifest.yml` still contained the scaffold placeholder in `project.engram_name`.
- **Fix:** Set the canonical project name to `cron-albo-pretorio`, as reported by Engram for this repository.
- **Learned:** Verify the project identity in the sync output; a successful command targeting a placeholder does not prove the repository memory was exported.
