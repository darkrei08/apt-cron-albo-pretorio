# Problems & solutions

> A running log of non-obvious problems encountered and how they were solved.
> Future-you (and the agent) will search this before re-debugging.

## Archive preview skipped creation of its temporary report directory
- **Symptom:** Manual archive dry-run redirected statistics to a path whose parent directory was created only by the skipped index-copy step.
- **Cause:** Report-only archive dispatch intentionally skips the current-index report setup.
- **Fix:** Create the temporary report directory unconditionally while seeding state.
- **Learned:** Do not rely on setup side effects from steps skipped by an Actions condition; test each dispatch path independently.

## `aimem sync` exported under a placeholder project name
- **Symptom:** `aimem sync` targeted `_engram_project_` and produced no repository chunks.
- **Cause:** `.ai/manifest.yml` still contained the scaffold placeholder in `project.engram_name`.
- **Fix:** Set the canonical project name to `cron-albo-pretorio`, as reported by Engram for this repository.
- **Learned:** Verify the project identity in the sync output; a successful command targeting a placeholder does not prove the repository memory was exported.
