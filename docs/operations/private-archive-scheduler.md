# Private archive scheduling and operator commands

## Topology (one active cloud publisher at a time)

| Mode | Where | Schedule | Telegram |
| --- | --- | --- | --- |
| Live local runner (default) | Compose `archive-runner` on the archive host | Entrypoint loop (`APT_ARCHIVE_LOOP=1`), one full pass hourly | Never (`--archive-private` sends nothing) |
| GitHub Actions backfill | `archive-backfill.yml` | Daily 03:30 UTC (= 04:30 CET / 05:30 CEST) dry-run + dispatch (dry-run default; live only with typed confirmation, READY doctor and initialized Dropbox state backend) | Never |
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
  manual dispatch additionally requires typing `RUN_CLOUD_BACKFILL`, a READY
  authenticated `--archive-doctor`, and `APT_REQUIRE_REMOTE_STATE=1` with
  `APT_ARCHIVE_STATE_BACKEND=dropbox`; scheduled runs remain dry-run.
- GitHub runners are ephemeral and this is a public repository: private
  registry state is **never** stored in Actions caches or artifacts
  (STATE-SEC; inventory at implementation time: 0 cache entries). The
  local backend remains the existing atomic JSON file and now stamps a
  monotonic `generation` plus a non-self-referential `digest` over
  version+generation+notices. The Dropbox backend stores the same schema
  at `APT_ARCHIVE_STATE_PATH` (default `/.apt-state/archive-registry.json`,
  outside the shared document root) and writes conditionally with
  Dropbox `files/upload` mode `update=<rev>`, `strict_conflict=true`,
  `autorename=false`; conflicts or ambiguous responses are resolved by
  digest readback, never by blind overwrite. Previous remote bytes are
  copied best-effort to `<state-path>.bak-<generation>` before overwrite.
  Checkpoint overhead on the live Dropbox backend is NOT VERIFIED yet.
- Writer ownership is procedural plus generation CAS: the local flock
  serializes local processes only, and the Dropbox CAS prevents a stale
  registry overwrite but cannot by itself prevent concurrent document
  side effects. Exactly one writer (local loop, hosted incremental,
  hosted backfill, or repair) may run at a time. Recovery after an
  interrupted writer: stop every writer, run `--archive-state-status`,
  compare generation/digest/backup, restore only if the authoritative
  generation is missing/corrupt, then resume a single writer.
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

## Remote state commands

```sh
# Authoritative backend status (generation/digest/counts; no secrets printed)
APT_ARCHIVE_STATE_BACKEND=dropbox python3 apt_cron.py --archive-state-status

# One-time migration from the local volume registry (fails if remote exists)
APT_ARCHIVE_STATE_BACKEND=dropbox python3 apt_cron.py --archive-state-init

# Export/restore the authoritative registry as a local file
APT_ARCHIVE_STATE_BACKEND=dropbox python3 apt_cron.py --archive-state-export /protected/archive-registry-backup.json
APT_ARCHIVE_STATE_BACKEND=dropbox python3 apt_cron.py --archive-state-restore /protected/archive-registry-backup.json

# Read-only remote verification for selected notices (manifest + hash/readback)
python3 apt_cron.py --archive-verify <ID>[,<ID>]
```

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
