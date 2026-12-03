# 0016 — Cron freshness watchdog

- Status: accepted
- Amends: [ADR 0015](0015-actions-sole-publisher.md) item 1, only to allow this monitoring schedule; the single publisher rule is unchanged
- Decision record: operator request of 2026-12-03 to be alerted when the hourly run stops or is delayed

## Context

`update-index.yml` declares an hourly schedule, but GitHub does not guarantee scheduled runs. On this repository the observed intervals between successful runs ranged from 4 to 26 hours over 21 runs (2026-11-26 to 2026-12-03), so the publisher can stop for most of a day without any failure and therefore without any GitHub notification.

A dead-man's switch cannot live inside the publisher itself: when the publisher does not run, its own check does not run either. GitHub throttles schedules per workflow, so a separate monitoring workflow can still fire while the publisher is delayed.

## Decision

1. **Monitor, never publisher.** `cron-watchdog.yml` only reads the Actions API. It does not read source data, does not call Telegram, does not commit and does not publish. The single publisher rule of ADR 0015 stands unchanged.
2. **Three-hour bound.** The watchdog fails when the last successful `update-index.yml` run is older than three hours, which triggers the GitHub Actions failure notification for the scheduled workflow.
3. **Fail closed.** A missing successful run, an unreadable timestamp and an API error all fail the check, so a broken monitor is visible instead of silent.
4. **No new credential.** The workflow uses the run's own `GITHUB_TOKEN` with `actions: read` only.

## Consequences

- ADR 0015 item 1 is read as "the only publication scheduler"; this monitoring schedule is not a scheduler of publication.
- Two GitHub failure notifications can now arrive for one incident: the publisher failure and the watchdog staleness. They mean different things, and the watchdog message names the age and the bound.
- The watchdog cannot detect a total Actions outage, because it is throttled by the same scheduler.

## Evidence

- Observed run gaps: 4.1h to 26.3h across the 21 recorded `update-index.yml` runs before this decision.
- `check_freshness.py` reads `GET /repos/{owner}/{repo}/actions/workflows/update-index.yml/runs?status=success&per_page=1`.
