# Private archive Compose stack

This stack is separate from the existing n8n Compose stack. It provides:

- Infisical self-hosted with PostgreSQL and Redis;
- a pinned rclone transfer harness for two independent remotes;
- local smoke verification without Dropbox, Google OAuth or production documents.

The stack does **not** yet connect `apt_cron.py`'s in-memory document bytes to the
transfer service. That integration remains the implementation work tracked by
issue #51 and ADR 0017/0018.

## Files

- `docker-compose.archive.yml`: Infisical, PostgreSQL, Redis and the `transfer`
  profile.
- `.env.archive.example`: non-secret configuration template.
- `scripts/archive-transfer.sh`: copies one digest-derived package to Dropbox and
  Google Drive remotes, then verifies each copy.
- `tests/fixtures/archive-smoke/`: non-production smoke input.

## Start Infisical locally

```sh
cp .env.archive.example .env.archive
chmod 600 .env.archive
$EDITOR .env.archive

docker compose --env-file .env.archive -f docker-compose.archive.yml config --quiet
docker compose --env-file .env.archive -f docker-compose.archive.yml up -d --wait infisical-db infisical-redis infisical
curl --fail http://127.0.0.1:8081/api/status
```

The first run creates persistent Docker volumes for PostgreSQL and Redis. Open
`http://127.0.0.1:8081` and create the local Infisical administrator. Keep the
same `INFISICAL_ENCRYPTION_KEY` for the lifetime of the database and back up both
that key and PostgreSQL before upgrades.

The Infisical image is pinned in the example to the official release observed
on 2026-12-05 (`infisical/infisical:v0.167.23`). PostgreSQL is pinned to the
supported `16-alpine` line instead of the upstream example's PostgreSQL 14,
which is past its 2026 end-of-life date. Both images must be reviewed and
upgraded only after checking upstream compatibility and backing up the database.

## Configure the two remotes

Inside Infisical, create one project/environment/path for the archive and store
these rclone variables there:

```text
RCLONE_CONFIG_DROPBOX_ARCHIVE_TYPE=dropbox
RCLONE_CONFIG_DROPBOX_ARCHIVE_TOKEN=<Dropbox OAuth token JSON>
RCLONE_CONFIG_DRIVE_ARCHIVE_TYPE=drive
RCLONE_CONFIG_DRIVE_ARCHIVE_TOKEN=<Google OAuth token JSON>
RCLONE_CONFIG_DRIVE_ARCHIVE_SCOPE=drive
```

Use the Google Drive remote for Google Workspace. The target folder paths are
provided separately as `ARCHIVE_DROPBOX_ROOT` and `ARCHIVE_DRIVE_ROOT`.

For a self-hosted Infisical CLI, use the local API endpoint and a Universal Auth
machine identity scoped to this project/environment/path. Do not put its client
secret in the repository or Compose file. The exact runtime shape is:

```sh
INFISICAL_API_URL=http://127.0.0.1:8081/api \
infisical run \
  --projectId="$INFISICAL_PROJECT_ID" \
  --env=prod \
  --path=/rclone \
  -- docker compose --env-file .env.archive -f docker-compose.archive.yml run --rm archive-transfer
```

The local CLI installation and Universal Auth login are operator-owned and are
not performed by this repository change.

## Local smoke test without cloud credentials

Use the local rclone backend in `.env.archive` as supplied by the example:

```sh
docker compose --env-file .env.archive -f docker-compose.archive.yml run --rm archive-transfer
```

Expected result:

- the fixture is copied to both local destinations;
- `rclone check --download` passes for both destinations;
- no Dropbox or Google network request occurs;
- `.archive-smoke-destinations/` remains ignored and can be removed after the
  test.

The smoke harness deliberately requires a relative `sha256/<digest>` package path
and uses `rclone copy --immutable`; it is not the final in-memory archive
implementation. The production integration must feed bytes through `rclone rcat`,
update the private registry and write the completion marker only after full
verification.

## Stop and inspect

```sh
docker compose --env-file .env.archive -f docker-compose.archive.yml ps
docker compose --env-file .env.archive -f docker-compose.archive.yml logs --tail=100 infisical
docker compose --env-file .env.archive -f docker-compose.archive.yml down
```

`down` keeps named volumes. Use a deliberate volume backup/retention procedure
before removing them; do not use `down -v` during normal operation.

## Current gate

Compose syntax and local smoke are the only authorized checks in this phase.
Real OAuth setup, Dropbox/Google transfers, `apt_cron.py` integration, registry
concurrency and production retention remain blocked until issue #51's acceptance
criteria are expanded and verified.
