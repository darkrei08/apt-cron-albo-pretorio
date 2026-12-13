# Private archive scheduling and operator commands

## Topology (one active cloud publisher at a time)

| Mode | Where | Schedule | Telegram |
| --- | --- | --- | --- |
| Live local runner (default) | Compose `archive-runner` on the archive host | Entrypoint loop (`APT_ARCHIVE_LOOP=1`), one full pass hourly | Never (`--archive-private` sends nothing) |
| GitHub Actions backfill | `archive-backfill.yml` | Daily 03:30 UTC (= 04:30 CET / 05:30 CEST) dry-run + dispatch (dry-run default, live with typed confirmation after CUT-04) | Never |
| GitHub Actions reconcile | `archive-reconcile.yml` | Daily 04:30 UTC (= 05:30 CET / 06:30 CEST), read-only dry-run | Never |
| Hourly publisher | `update-index.yml` | Hourly cron | Yes (test profile secrets) |

Rules:

- Concurrency is per resource (CUT-08): Telegram publishing keeps the
  `publish-acts` group; the cloud archive writer uses
  `archive-cloud-writer`; reconciliation uses `archive-reconcile`. The
  state they touch is disjoint (Telegram state + public index vs archive
  registry + cloud packages), so a long backfill no longer delays the
  hourly Telegram run. One writer per resource remains mandatory.
- The local runner lock (`/state/archive-registry.json.lock`) serializes
  local processes only. It cannot see GitHub-hosted runs. **Never run a live
  GitHub backfill while the local runner is active** (and vice versa).
- Cloud credentials stay out of the public repository: locally they live in
  Infisical (`/rclone` path, injected by the entrypoint); in GitHub they must
  be repository secrets of the protected `cloud-archive` environment. A live
  manual dispatch additionally requires typing `RUN_CLOUD_BACKFILL`;
  scheduled runs rely on the secrets alone.
- GitHub runners are ephemeral. The Actions cache (`archive-registry-*`)
  is **non-authoritative acceleration only** (CUT-04): GitHub saves cache
  only when the job completes successfully (a timeout/cancel loses the
  newest checkpoints), cache contents are readable by anyone who can open
  a PR on this public repository, and eviction is silent. The
  authoritative registry backend is the planned Dropbox state sync
  (atomic replace + generation check, CUT-04/CUT-07); until it lands,
  scheduled hosted runs are dry-run only and live writes stay on the
  local loop runner. Rendered `--archive-doctor` preflight must pass
  before any hosted live run.
- With GitHub-hosted live backfills the home host can stay off: no local
  runner is required. The flip side is the one-publisher rule below — stop
  the local loop before the first scheduled/dispatch live run.
- Delayed/canceled runs lose nothing: per-act checkpoints land in the
  registry after each destination verification, and the next pass resumes
  from pending/failed state only. Verified deliveries are never resent.

## Cutover procedure (one-shot manual runs -> hourly loop)

1. Stop the one-shot runner: `docker compose stop archive-runner`
   (or `docker stop dev-archive-runner-1` for the manually started container).
2. Rebuild with the loop entrypoint and start the service:
   `docker compose --env-file .env.archive -f docker-compose.archive.yml --profile private-archive up -d --build archive-runner`
3. Confirm the loop in logs: `docker logs -f dev-archive-runner-1` shows a
   pass banner, then `archive pass finished ... next pass in 3600s`.
4. To go back to GitHub-hosted live backfills instead: stop the local
   service first, configure the `cloud-archive` environment secrets, then
   dispatch `archive-backfill.yml` with `confirm_live=RUN_CLOUD_BACKFILL`.

## Operator commands (archive host)

```sh
# Status counts (sanitized JSON: discovered, per-destination verified/
# pending/conflict, telegram delivered/ambiguous/missing, revisions)
docker compose --env-file .env.archive -f docker-compose.archive.yml --profile private-archive run --rm archive-runner --archive-status

# Full unified ledger (LOCAL/PRIVATE ONLY: contains message ids)
docker compose --env-file .env.archive -f docker-compose.archive.yml --profile private-archive run --rm archive-runner --archive-ledger

# Dry-run (read-only, contacts the source, transfers nothing)
docker compose --env-file .env.archive -f docker-compose.archive.yml --profile private-archive run --rm archive-runner --archive-private-dry-run

# Single-notice canary / resume one act
docker compose --env-file .env.archive -f docker-compose.archive.yml --profile private-archive run --rm archive-runner --archive-private --archive-only-notice <ID>

# Live logs of the running service
docker logs -f dev-archive-runner-1
```

Note: one-shot `compose run` invocations bypass the loop
(`APT_ARCHIVE_LOOP` is only set on the long-running service), so canaries
still execute exactly once.
