# Private archive Compose stack

This stack is separate from the existing n8n Compose stack. It provides:

- Infisical self-hosted with PostgreSQL and Redis;
- a pinned rclone transfer harness for two independent remotes;
- local smoke verification without Dropbox, Google OAuth or production documents.

The stack does **not** send anything to Telegram. It copies the official documents
the Telegram run already announces, and it never writes a Telegram publication
state or rebuilds the public index.

## What runs where

| Piece | What it does | Verified |
| --- | --- | --- |
| `infisical-db`, `infisical-redis`, `infisical` | Self-hosted secret store on `127.0.0.1:8081` | yes |
| `archive-runner` (profile `private-archive`) | `apt_cron.py --archive-private`: fetch bytes in memory, `rclone rcat` to Dropbox and Drive, verify, marker | yes, with local rclone backends |
| `archive-transfer` (profile `transfer`) | Legacy packaged-directory smoke harness | yes |
| Real Dropbox and Google OAuth tokens | Required input | no, operator step |

## Files

- `docker-compose.archive.yml`: Infisical, PostgreSQL, Redis, `archive-runner`
  and the `transfer` smoke profile.
- `Dockerfile.archive`: python3 + rclone 1.76.0 + Infisical CLI 0.45.19.
- `scripts/archive-entrypoint.sh`: injects secrets from Infisical when a token is
  present, otherwise runs with the variables already in the environment.
- `private_archive.py`: registry, digest paths, single-writer lock, `rcat`,
  verification and the completion marker.
- `.env.archive.example`: non-secret configuration template.
- `scripts/archive-transfer.sh`: legacy smoke harness for a packaged directory.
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
INFISICAL_DOMAIN=http://127.0.0.1:8081 \
infisical run \
  --projectId="$INFISICAL_PROJECT_ID" \
  --env=prod \
  --path=/rclone \
  -- docker compose --env-file .env.archive -f docker-compose.archive.yml run --rm archive-transfer
```

The local CLI installation and Universal Auth login are operator-owned. The
`archive-runner` image already ships the CLI, so the host does not need it.

## Run the private archive

The runner fetches every official document into memory, streams the bytes with
`rclone rcat` into the human act folder
(`/Ced/Albo_Pretorio/<YYYY>/<YYYY-MM-DD>_<numero>__<responsabile>__<titolo>/` on Dropbox,
`Ced/Albo_Pretorio/...` on Drive), reads them back and compares size and
SHA-256, and writes `_tecnico/.archive-complete.json`, `index.json` and
`manifest.json` only after the whole inventory matches. A verified notice is skipped on the next run
without downloading or uploading a byte.

Dry run first; it contacts the source read-only and transfers nothing:

```sh
docker compose --env-file .env.archive -f docker-compose.archive.yml \
  run --rm archive-runner --archive-private-dry-run
```

Then the live run, with the machine-identity token:

```sh
export INFISICAL_TOKEN=$(infisical login --method=universal-auth \
  --client-id="$INFISICAL_CLIENT_ID" \
  --client-secret="$INFISICAL_CLIENT_SECRET" --silent --plain)
export INFISICAL_PROJECT_ID=<archive project id>
export INFISICAL_DOMAIN=http://127.0.0.1:8081

docker compose --env-file .env.archive -f docker-compose.archive.yml \
  run --rm archive-runner
```

Without `INFISICAL_TOKEN` the runner uses the `RCLONE_CONFIG_*` variables that
are already in `.env.archive`. That is the second allowed secret source; do not
mix the two in one run.

Success JSON:

```json
{"notices": 752, "pending": 26, "staged": 26, "dry_run": false}
```

`archive_errors` is present only when a notice could not be verified on every
destination; the registry records `partial`, `conflict` or `access-error` per
destination and the next run retries only what is unresolved.

## Registry and conflict behaviour

- Registry: `archive_state/archive-registry.json` inside the Compose volume, or
  `APT_ARCHIVE_REGISTRY_PATH` on the host.
- One local single-writer lock; a second concurrent process fails closed.
- An existing object with a different size is a `conflict`: that destination is
  aborted and nothing is overwritten.
- A failed upload leaves the file `pending`, the destination `partial`, and the
  rest of the package still uploads.
- No atomic-create, WORM or legal-retention guarantee is claimed.
- The registry holds metadata, hashes and status only. No document bytes, tokens,
  chat IDs or rclone configuration.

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

Verified locally:

- Compose config and Infisical `--wait` health, `/api/status` returns `Ok`;
- `archive-runner` image build with rclone 1.76.0 and Infisical CLI 0.45.19;
- `rclone rcat` upload, read-back verification, completion marker, idempotent
  rerun and conflict abort against real rclone 1.76.0 local backends;
- the CLI reaches the self-hosted instance over `archive-control` and returns a
  real `403` for an invalid token.

Still operator-owned and therefore unverified here:

- Dropbox and Google Workspace OAuth tokens;
- a real transfer to either cloud provider, including Google Drive duplicate-path
  behaviour;
- provider-side retention or versioning.

The archive never publishes to Telegram and never rebuilds the public index.
