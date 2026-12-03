# Problems & solutions

> A running log of non-obvious problems encountered and how they were solved.
> Future-you (and the agent) will search this before re-debugging.

## Archive preview skipped creation of its temporary report directory
- **Symptom:** Manual archive dry-run redirected statistics to a path whose parent directory was created only by the skipped index-copy step.
- **Cause:** Report-only archive dispatch intentionally skips the current-index report setup.
- **Fix:** Create the temporary report directory unconditionally while seeding state.
- **Learned:** Do not rely on setup side effects from steps skipped by an Actions condition; test each dispatch path independently.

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
