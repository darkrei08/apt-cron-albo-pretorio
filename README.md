# cron-albo-pretorio

Publishes new and changed notices from the official APT Basilicata public notices register to a Telegram channel, and keeps a public index of the current notices published from this repository. The job uses only Python's standard library and calls no LLM.

The repository publishes notices to two surfaces: the Telegram Destination and the committed `public/index.*`. It also keeps `public/telegram-index.json`, a cross-index of successful Telegram message IDs by notice and fingerprint. It does not archive official documents or delete channel messages; Telegram sends occur only through an explicit publication command or the scheduled GitHub Action.

GitHub CI/CD and publication instructions are in [docs/ci-cd.md](docs/ci-cd.md). The machine-readable CLI contract is in [docs/cli-contract.md](docs/cli-contract.md) and [docs/validation/cli-contract.json](docs/validation/cli-contract.json). Source-backed evidence for the external tooling decision is in [docs/validation/external-tooling-evidence.md](docs/validation/external-tooling-evidence.md). Local n8n automation is described in [docs/automation/n8n.md](docs/automation/n8n.md). The separate Infisical and rclone archive Compose stack is documented in [docs/operations/private-archive-compose.md](docs/operations/private-archive-compose.md); it is a local preparation harness until issue #51's in-memory integration is implemented. The Wayfinder map is [APT public notices crawler and notification plan](https://github.com/darkrei08/apt-cron-albo-pretorio/issues/1). It records the operator decisions and the linked ticket graph. The current dependency order is in [docs/wayfinder-execution-order.md](docs/wayfinder-execution-order.md). Decision records are in [docs/adr/](docs/adr/), and the historical Telegram validation checklist is in [docs/validation/telegram-private-channel.md](docs/validation/telegram-private-channel.md). The operator-only protected-host checklist is in [docs/operations/operator-handoff.md](docs/operations/operator-handoff.md).

## Architecture

![cron-albo-pretorio architecture](docs/architecture.svg)

Hourly GitHub Action runs `apt_cron.py`, which fetches notices from the APT API, publishes new/changed acts to Telegram, persists fingerprints in `notices.json` state, and regenerates the committed `public/index.*` (served by GitHub Pages). Diagram generated with [Archify](https://github.com/tt-a1i/archify); the private archive stack is a separate local harness, not shown.

## Architecture

![cron-albo-pretorio architecture](docs/architecture.svg)

Hourly GitHub Action runs `apt_cron.py`, which fetches notices from the APT API, publishes new/changed acts to Telegram, persists fingerprints in `notices.json` state, and regenerates the committed `public/index.*` (served by GitHub Pages). Diagram generated with [Archify](https://github.com/tt-a1i/archify); the private archive stack is a separate local harness, not shown.

## How it works

1. Reads the official APT Basilicata public notices API once per run.
2. Extracts every public field the register exposes for an act, including title, category, sector, publication dates, year, notice number, status and the procedural responsible person, excluding internal account, login, audit and remaining responsible-person keys.
3. Reads the official published PDF and every downloadable attachment link from the source attachment endpoint and caches them in local state.
4. Compares SHA-256 fingerprints with local state.
5. Sends a short Telegram HTML message with the official links, then uploads the published PDF and every downloadable attachment for new or changed notices: the bytes are fetched into memory and posted in multipart `sendDocument` bodies, bounded at 50 MB and never written to disk. Each document URL is sent once; the caption identifies the act number and year.
6. Saves each successful Telegram `message_id` with its notice identity and fingerprint; the GitHub Action exports the message and PDF references to `public/telegram-index.json`. Historical messages without saved IDs remain unknown.
7. Regenerates `public/index.json`, `public/index.md` and `public/index.html` from the same published fields.
8. Saves state incrementally after each successful message and document, and commits a notice fingerprint only after all its documents have uploaded.
9. The hourly GitHub Action publishes new and changed notices, writes hourly and daily reports, and commits generated files. Its manual dispatch defaults to an archive dry-run; a live archive backfill is gated by the explicit confirmation `PUBLISH_ARCHIVE_TO_DESTINATION`.

Messages are always published oldest to newest, so within one run the newest act is the last message in
the chat. The index keeps the source order, newest first.

The message is sent with `parse_mode` `HTML` ([ADR 0009](docs/adr/0009-readable-telegram-act-message.md)).
A bold headline, the underlined act number and year, the title, the publication and expiry dates, the
procedural responsible person, the document date when the source has one, the category and sector
hashtags, the status and the labelled official, PDF and attachment links are visible. The headline uses one of four fixed Italian labels for new, updated,
expired or archived acts. Precedence is updated, expired, archived, new. The state comes from fields
already published plus the run mode, so the headline adds no source field and needs no state migration.
The renderer places remaining non-empty public fields in an expandable `<blockquote>` when the
message budget permits; normal messages stay short while the 4096-character bound may clip trailing
quote lines for pathological input. When the
source has no expiry date, the quote uses the tested Italian unknown-expiry marker. Every dynamic value is HTML-escaped, and the rendered HTML is bounded to 4096
characters.

The first scheduled run seeds notice state from the current source without publishing. This avoids an initial channel flood. An archive backfill instead seeds only from `public/telegram-index.json`, so current-index membership is not treated as proof of a Telegram send. Scheduled seeding treats index membership as sent, except where `public/telegram-index.json` already proves a newer text delivery: a run that sent an updated notice and then failed before rebuilding the index does not resend that text. For a notice the Telegram index already tracks, its recorded PDFs are the delivery evidence: a URL it does not record stays pending and is retried, even if `public/index.json` was already rebuilt. The manual Action's dry-run reports eligible archive notices and pending PDF uploads without sending them or committing delivery state: it seeds a scratch state under the runner temp directory, so `APT_STATE_PATH` is never created or modified by a dry run.

State tracks the fingerprint of the last sent text message separately from the notice fingerprint. If a run stops after the message, the next unchanged run uploads only the missing document URLs and sends no second message. A legacy state seeds that sent-message fingerprint only for notices whose document was already uploaded, so migration does not duplicate text messages or upload documents for acts that were only seeded. A text change opens a new fingerprint record, while each PDF `message_id` stays under the fingerprint whose run uploaded it, so the cross-index never reattributes an earlier document to a later text version.

Fingerprints cover every published field, so a deploy that changes the field set changes every fingerprint. Move or delete `APT_STATE_PATH` once before the first run after such a change; otherwise that run publishes every current notice as an update.

The publication boundary is fixed by [ADR 0005](docs/adr/0005-publication-boundary.md) and [ADR 0011](docs/adr/0011-publish-procedural-responsible.md): there are two publication surfaces, the Telegram channel and the committed `public/index.*`, and both carry the same field set. Every public field of an act is published, including `Titolo`, `Settore` and `Responsabile` (`cntResponsabileProcedimento`); the internal account, login, audit and remaining responsible-person keys (`cntAutore*`, `cntResponsabile*Login`, `cntResponsabilePubblicazione*`, `ultimaAnnotazione*`) never leave the source projection.

The source API exposes notice discovery only as a read-only `POST /api/pap/filter`, confirmed by the [official OpenAPI document](https://siopi.publisys.it/kapi-aptbasilicata/v3/api-docs). The user authorized that POST. The published PDF and every downloadable attachment link are read with `GET /api/pap/files/{id}`. Publishing uses `POST /sendMessage` and `POST /sendDocument` with document bytes in multipart bodies.

The implementation is tracked in [Publish only new APT notices with PDF links and generated index](https://github.com/darkrei08/apt-cron-albo-pretorio/issues/8).

During planning, the [`api-anything`](https://github.com/goodnight000/api-anything) skill was used to inspect the site's own traffic and identify the source request. The runtime script does not call `api-anything` or require Node. [`fast-anything`](https://github.com/EL4CTEO/fast-anything) is recorded in the map as a future performance aid, not an extraction dependency.

## Requirements

- Python 3.11 or newer
- A Telegram bot with permission to post in the destination channel
- Write access to a local state directory

No third-party Python package is required.

## Configuration

| Variable | Required | Default | Purpose |
| --- | --- | --- | --- |
| `APT_TELEGRAM_PROFILE` | no | `production` | Destination profile: `production` or `test`; selects which credential names are read |
| `TELEGRAM_BOT_TOKEN` | yes in `production` mode, unless `--dry-run` or `--refresh-index` | none | Production bot token; only from the environment or a protected env file |
| `TELEGRAM_CHAT_ID` | yes in `production` mode, unless `--dry-run` or `--refresh-index` | none | Production channel or chat identifier |
| `APT_TEST_TELEGRAM_BOT_TOKEN` | yes in `test` mode, unless `--dry-run` or `--refresh-index` | none | Legacy profile name for the production-classified GitHub Actions bot token; see [ADR 0014](docs/adr/0014-production-credential-override-and-destination-channel.md) |
| `APT_TEST_TELEGRAM_CHAT_ID` | yes in `test` mode, unless `--dry-run` or `--refresh-index` | none | Legacy profile name for the production-classified Destination chat id; see ADR 0014 |
| `APT_SOURCE_URL` | no | `https://siopi.publisys.it/kapi-aptbasilicata/api/pap/filter` | API base URL, without query string |
| `APT_NATURE_ID` | no | `200152` | Notice category identifier from the source |
| `APT_PAGE_SIZE` | no | `20` | Number of notices requested per run |
| `APT_DETAIL_BASE` | no | `https://siopi.publisys.it/sito-aptbasilicata/albo-pretorio/dettaglio` | Base URL used to build official detail links |
| `APT_ATTACHMENTS_BASE` | no | `https://siopi.publisys.it/kapi-aptbasilicata/api/pap/files` | Base URL for official PDF and attachment link lookup |
| `APT_INDEX_DIR` | no | `public` | Directory receiving generated index files |
| `APT_STATE_PATH` | no | `state/notices.json` | File holding fingerprints, cached document links, sent document URLs and Telegram message IDs |
| `APT_ENV_FILE` | no | `.env` in the repository root | Alternative `KEY=VALUE` file loaded before any setting |

The generated `state/` directory and Telegram credentials are not committed.

## Destination profiles and where secrets belong

The default profile is `production` for CLI and manual runs. `APT_TELEGRAM_PROFILE=test`
selects the legacy `APT_TEST_TELEGRAM_*` names. Under [ADR 0014](docs/adr/0014-production-credential-override-and-destination-channel.md),
GitHub Actions uses that profile with production-classified Destination-channel credentials. The
program reads only the names selected by the profile; the two name sets never fall back to each
other, and an unknown profile exits with code `2`.

| Profile | Required variables | Where the operator writes them |
| --- | --- | --- |
| `production` | `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` | Protected file `/etc/apt-cron/albo.env`, mode `0600`, or a gitignored local `.env` for development. Set `APT_ENV_FILE` at that file for CLI or manual runs. |
| `test` | `APT_TEST_TELEGRAM_BOT_TOKEN`, `APT_TEST_TELEGRAM_CHAT_ID` | A gitignored local file such as `.env.test` for isolated checks, mode `0600`. In GitHub Actions these names hold protected production-classified Destination credentials per ADR 0014; never install them in the host cron. |

Never put a token or chat id in a shell command, crontab line, issue, log, commit or this README.
The script redacts the selected token in its error output. A token pasted into a chat must be treated
as exposed and rotated before use.

Configuration can come from a local `KEY=VALUE` file instead of the shell environment. Before
reading any setting the script loads `$APT_ENV_FILE`, or `.env` in the repository root when that
variable is unset, and it never overrides a variable that is already set, so a real environment
value always wins. Blank lines, `#` comments, an optional `export ` prefix and surrounding quotes are
accepted. `.env` and `.env.*` are gitignored, so a local env file is never committed; the variable
names and placeholders are documented in the configuration table above. Do not store a
base64-encoded credential: base64 is not encryption, and
an encoded token in the repository or in Git history is a leaked token.

## Test message template

The renderer sends HTML through `sendMessage` with `parse_mode: HTML`. The synthetic shape below is
its structural template; real values are escaped and clipped before sending:

```html
<b>Nuovo atto APT Basilicata</b>
<u>Atto &lt;number&gt;/&lt;year&gt;</u>

<b>Collegamenti</b>
<a href="https://.../dettaglio/&lt;id&gt;/dettaglio-pap">Atto ufficiale</a>
<a href="https://.../download/unico/...">PDF ufficiale</a>
<a href="https://.../download/single/...">Allegato</a>

<b>Titolo</b>
&lt;title&gt;

<b>Date e responsabile</b>
Pubblicato il: &lt;dd/mm/yyyy&gt;
Scade il: &lt;dd/mm/yyyy&gt;
Responsabile: &lt;responsible&gt;

<b>Classificazione e stato</b>
#Categoria_Con_Sottolineature #SETTORE
Stato: &lt;status&gt;

<blockquote expandable>Label: value</blockquote>
```

Blank lines separate four visible groups: links, title, dates and responsibility, and
classification and status. Section names use bold text; field values stay plain. Two or more
attachments are numbered `Allegato 1`, `Allegato 2`, and so on. No emoji is used: Telegram supports
them, but they do not add reliable meaning to an administrative notice.

The first line changes to `Atto aggiornato`, `Atto scaduto` or `Atto archiviato` according to the
state of the notice. Tests in `tests/test_apt_cron.py` use fake transports and synthetic notices; they
never contact Telegram. Use `APT_TELEGRAM_PROFILE=test` and isolated state/index paths for any live
private-channel check.

## Run

Simulate a read without publishing or writing state:

```sh
python3 apt_cron.py --dry-run
```

Rebuild `public/index.*` from the current source without credentials and without touching state. This
is the path the hourly workflow uses:

```sh
python3 apt_cron.py --refresh-index
```

Publish the whole published archive, not just the current window, oldest act first and with no index
rebuild. This is a one-off recovery path: it reads every page the source holds and sends a message
when the act's `sent_messages` fingerprint does not match the current fingerprint. Acts seeded by a
normal run are still published because seeding fills `notices` but leaves `sent_messages` empty. It
publishes nothing on a rerun of unchanged acts. Archived acts that
no longer expose documents still produce their metadata message; only the document messages are omitted.

```sh
python3 apt_cron.py --backfill --dry-run   # read the archive and report without sending
python3 apt_cron.py --backfill            # publish it, credentials required
```

### CLI command reference

| Command | Credentials | Effect |
| --- | --- | --- |
| `python3 apt_cron.py --dry-run` | none | Reads the source and reports counts, including pending PDF uploads; no state and no index write. |
| `python3 apt_cron.py --refresh-index` | none | Rebuilds `public/index.*` only; no state and no Telegram traffic. |
| `python3 apt_cron.py --backfill --dry-run` | none | Reads the whole archive and reports counts, including pending PDF uploads, without publishing. |
| `python3 apt_cron.py --backfill` | selected profile | Publishes the archive oldest first; no index rebuild. |
| `python3 apt_cron.py` | selected profile | Publishes new or changed notices in the current window and rebuilds the index. |

Set the profile and the environment file outside the command that contains secrets. For example,
run a local test check with `APT_ENV_FILE=.env.test APT_TELEGRAM_PROFILE=test python3 apt_cron.py --backfill --dry-run`;
the dry run still sends nothing.

Publish new or changed notices with a local credentials file inside the repository. The script
loads it itself, so no shell sourcing is needed and no credential reaches shell history:

```sh
touch .env
chmod 600 .env
$EDITOR .env
python3 apt_cron.py
```

Publishing from a protected environment file outside the repository, readable only by the service
user, is equally supported. Point `APT_ENV_FILE` at it to have the script load it:

```sh
export APT_ENV_FILE=/etc/apt-cron/albo.env
export APT_TELEGRAM_PROFILE=production
python3 apt_cron.py
```

GitHub Actions is the only scheduler and publisher. A host cron is not installed or activated;
[ADR 0015](docs/adr/0015-actions-sole-publisher.md) supersedes the earlier two-scheduler decision.
For a manual local run, use an isolated state path and a protected environment file. Never add token
or chat values to a shell command, crontab or commit.

The hourly `.github/workflows/update-index.yml` workflow publishes new or changed acts and refreshes
the generated index. It uses the protected `APT_TEST_TELEGRAM_*` repository secrets with the `test`
profile; ADR 0014 classifies those values as production Destination-channel credentials. Live runs
first resync the checkout to the publisher branch tip after taking the `publish-acts` concurrency slot,
so a run queued behind another publisher seeds from the committed delivery progress instead of the
commit it was queued on. Scheduled runs seed state from `public/index.json` and
`public/telegram-index.json`; manual archive runs seed only from the Telegram index. Manual dispatch
defaults to an archive dry-run, which needs no Telegram credentials and reports `Archive preview only;
nothing was sent.` together with the notice messages and the pending PDF uploads it would attempt. A
live archive run requires the exact
confirmation `PUBLISH_ARCHIVE_TO_DESTINATION` and is never scheduled. Successful Telegram IDs are
exported to `public/telegram-index.json`, including partial progress after a failed run, and the Action
commits `public/`, reports and the cross-index with the repository `GITHUB_TOKEN`. Runtime notice state
is never committed. The job summary shows the check time in `Europe/Rome` and the run outcome.

To check whether a local dry run would send anything, convert its JSON output to a readable report:

```sh
APT_ENV_FILE=/etc/apt-cron/test-credentials.conf APT_TELEGRAM_PROFILE=test \
  APT_STATE_PATH=/tmp/apt-cron-state/notices.json python3 apt_cron.py --dry-run > /tmp/apt-cron-stats.json
python3 hourly_report.py --stats /tmp/apt-cron-stats.json --stdout
```

`published: 0` means no new or changed act would be published. Open the latest `Publish acts and reports`
workflow run in GitHub Actions and read the `Build hourly and daily reports` step summary for the
scheduled result.

## Download section

**What is downloaded:** the JSON notice list, the JSON attachment-link list, and the bytes of the published PDF plus every downloadable attachment. Document bytes are fetched into memory, sent to Telegram in multipart `sendDocument` bodies and never written to disk. Telegram does not fetch the source URL itself (that failed live with `400 Bad Request: failed to get HTTP URL content`). Any document above 50 MB is rejected before the upload and fails the run.

**Where it is downloaded from:** `https://siopi.publisys.it/kapi-aptbasilicata/api/pap/filter?page=0&size=<APT_PAGE_SIZE>` by read-only POST, and `https://siopi.publisys.it/kapi-aptbasilicata/api/pap/files/{id}` by GET for notices not already cached in state. Requests use `User-Agent: apt-cron/1.0` and a 20-second timeout. With `--backfill` the same POST is sent without the two publication-window criteria and once per page, up to the page count the source reports.

**When:** once per invocation. The intended schedule is hourly, but scheduling is the operator's choice and is not performed by the script.

**Where it is saved:** raw responses and document bytes stay in memory. SHA-256 fingerprints, cached official document URLs, sent URLs and Telegram message IDs are written to runner-local `APT_STATE_PATH` (`state/notices.json` by default). The workflow exports numeric message references, keyed by Notice identity and fingerprint, to `public/telegram-index.json`; it never includes the configured token or `chat_id`. Generated public index files are committed by GitHub Actions and published by GitHub Pages. No document bytes are written. The field allowlist publishes every public field of a notice, so free-text fields are published text; it excludes only the internal account, login, audit and remaining responsible-person keys listed above.

**What the project does:** reads public metadata and official document links, publishes a short message followed by the published PDF and every downloadable attachment, records fingerprints and sent URLs, and regenerates the published index from the same allowed fields. It does not copy official documents into the repository or into a local archive.

**What the operator is responsible for:** providing credentials through a gitignored local `.env`, an
`APT_ENV_FILE` file, or the protected environment file, choosing the state and index paths, scheduling
the job, protecting logs, checking that the Telegram bot has the right permissions, monitoring failures, and answering data-rights requests. Withdrawal is not automated: a withdrawn notice stays in the channel as the permanent record and leaves the index on the next hourly refresh (ADR 0004). Publishing a key that the allowlist excludes (an internal account, login, audit or remaining responsible-person field) would require a new Wayfinder decision; every other public field of an act is already published, including the procedural responsible person under ADR 0011. After a change to the field set, reseed state once as described above.

**Not verified:** no production cron schedule was installed. A live `sendMessage` and multipart `sendDocument` both succeeded in the private validation channel: one notice produced one text message and two documents; the historical fixture contained PDFs only and did not validate non-PDF attachments. That validation predates the current HTML message format, so live HTML rendering and live all-attachment delivery remain unverified until the private checklist is rerun; their simulated behavior is covered by unit tests. A `sendDocument` that passed the official PDF URL failed earlier with `400 Bad Request: failed to get HTTP URL content`, which is why documents are now uploaded as bytes. The `--refresh-index` path was exercised against the live source; long-term source availability, workflow longevity and rendering in other Telegram clients remain unverified.

## Production checks

- `APT_PAGE_SIZE` must be a positive integer; invalid values exit with status 2.
- Runtime failures print a single redacted line, so `TELEGRAM_BOT_TOKEN` is not written to logs.
- Telegram HTTP `429` responses are retried with the `Retry-After` header or the JSON
  `parameters.retry_after` body, up to six attempts and a 60-second cap per wait. Transient Telegram
  connection resets are retried with exponential backoff up to the same bound; non-Telegram requests
  are not retried.
- Telegram HTML is bounded to 4096 characters; the expandable quote is clipped and, only if the visible part alone overflows, its trailing lines are dropped. Tags stay balanced, so Telegram accepts the message.
- Every dynamic value is escaped with `html.escape(..., quote=True)` before it reaches the HTML message.
- Document captions state the act number and year and are bounded to 1024 characters.
- `--refresh-index` needs no Telegram credentials, writes no state and sends nothing.
- `--backfill` reads the whole archive page by page, publishes oldest to newest, writes no index and
  keeps state per successful publish, so an interrupted backfill resumes on the next run. It cannot be
  combined with `--refresh-index`.
- A failed document upload leaves the notice fingerprint uncommitted; the next unchanged run retries only
  the missing document URLs and never resends the text message.
- Cached document links are refreshed when a notice's source metadata changes; unchanged notices reuse their
  cached links.
- `.github/workflows/quality.yml` compiles and runs the full test suite on pushes to `main`, pull requests, manual dispatch and reusable calls.
- `.github/workflows/update-index.yml` is the sole hourly publisher and commits generated index and reports.

## Tests

Run the full suite:

```sh
python3 -m unittest discover -s tests -v
```

The tests use local fixtures and fake transports; they do not contact APT Basilicata or Telegram. They cover the published outputs (Telegram HTML, captions, index files), the exact message layout, the four state headlines and their precedence, HTML escaping of hostile values, the unknown-expiry note, the multipart document upload and its 50 MB bound, the exact included and excluded field sets, the unchanged dedupe behavior, PDF and non-PDF attachments, partial document-failure recovery, the credential-free refresh path, the archive criteria and pagination, the oldest-to-newest publication order and the `--backfill` path.

## Private archive: commands from zero to local proof

The private archive stack is separate from n8n. It starts Infisical with PostgreSQL
and Redis and exposes Infisical only on loopback. The rclone service is a one-shot
`transfer` profile. The commands below prove the stack and the two destination
shapes without contacting Dropbox or Google Workspace.

### 1. Check prerequisites

```sh
python3 --version
python3 -m unittest discover -s tests -q
docker --version
docker compose version
```

### 2. Create the local configuration

```sh
cp .env.archive.example .env.archive
chmod 600 .env.archive
$EDITOR .env.archive
```

Generate values locally and paste them into `.env.archive`; do not commit or paste
them into a command, issue, log or chat:

```sh
openssl rand -hex 16       # INFISICAL_ENCRYPTION_KEY
openssl rand -base64 32    # INFISICAL_AUTH_SECRET
```

Use a URL-safe value for `INFISICAL_DB_PASSWORD` and the same value in
`INFISICAL_DB_CONNECTION_URI`. Keep `INFISICAL_ENCRYPTION_KEY` backed up. Losing
it makes the stored Infisical secrets unreadable.

### 3. Validate and start Infisical

```sh
docker compose --env-file .env.archive \
  -f docker-compose.archive.yml config --quiet

docker compose --env-file .env.archive \
  -f docker-compose.archive.yml up -d --wait \
  infisical-db infisical-redis infisical

curl --fail http://127.0.0.1:8081/api/status
```

Open `http://127.0.0.1:8081`, create the first Infisical administrator, then
create an archive project, a `prod` environment and the `/rclone` path.

#### Access from the office Windows PC (test phase)

The Compose file publishes Infisical on three binds for testing:
`127.0.0.1:8081` (this host), `100.95.65.95:8081` (Tailscale) and
`192.168.87.15:8081` (LAN). From the office PC (`100.95.231.124`) open:

```text
http://192.168.87.15:8081/admin/signup   (first run only)
http://100.95.65.95:8081                 (Tailscale, preferred after setup)
```

In PowerShell on the Windows PC, locate the existing rclone configuration
without printing its tokens:

```powershell
rclone config file
Test-Path "$env:APPDATA\rclone\rclone.conf"
```

Expected path: `C:\Users\Admin\AppData\Roaming\rclone\rclone.conf`.
Copy from that file only the value after `token =` for the Dropbox remote and
for the Google Drive remote. Paste those JSON values into Infisical (step 4),
never into chat, Git or shell history.

#### Infisical UI walkthrough

1. Sign up as administrator, then create a project named `archivio`.
2. Set the environment slug to `prod` and create the folder path `/rclone`.
3. Open Secrets for environment `prod`, path `/rclone`, and add the seven
   variables from step 4 below.
4. Open Access Control, create a Universal Auth identity `archive-runner`
   limited to project `archivio`, environment `prod`, path `/rclone` only.
5. Save the returned Client ID. Keep the Client Secret only in the protected
   `.env.archive` on the server host; do not paste it into chat.

The server already verified both providers with rclone 1.76.0
(`rclone about dropbox_archive:` and `rclone about drive_archive:`) using the
tokens stored only in `.env.archive` (mode `0600`).

### 4. Add Dropbox and Google Workspace secrets

Create a Universal Auth machine identity restricted to that project, environment
and path. Store these variables in Infisical, never in Git or Compose:

```text
RCLONE_CONFIG_DROPBOX_ARCHIVE_TYPE=dropbox
RCLONE_CONFIG_DROPBOX_ARCHIVE_TOKEN=<Dropbox OAuth token JSON>
RCLONE_CONFIG_DRIVE_ARCHIVE_TYPE=drive
RCLONE_CONFIG_DRIVE_ARCHIVE_TOKEN=<Google OAuth token JSON>
RCLONE_CONFIG_DRIVE_ARCHIVE_SCOPE=drive
RCLONE_CONFIG_DRIVE_ARCHIVE_CLIENT_ID=<Google OAuth client_id>
RCLONE_CONFIG_DRIVE_ARCHIVE_CLIENT_SECRET=<Google OAuth client_secret>
```

Google Workspace is accessed through rclone's `drive` backend. Set the destination
folders in the protected `.env.archive` file:

```text
APT_ARCHIVE_DROPBOX_ROOT=CED/APT-Basilicata
APT_ARCHIVE_DRIVE_ROOT=Ced/APT-Basilicata
```

Install the official Infisical CLI only if you want to run it from the host; the
`archive-runner` image already contains it.

```sh
infisical --version
```

Log in with Universal Auth without placing the client secret in shell history:

```sh
export INFISICAL_DOMAIN=http://127.0.0.1:8081
infisical login --method=universal-auth \
  --client-id="$INFISICAL_CLIENT_ID" \
  --client-secret="$INFISICAL_CLIENT_SECRET" \
  --silent --plain
```

### 5. Run the private archive

The runner copies the official documents the Telegram run already announces. It
fetches the bytes into memory, streams them with `rclone rcat` into the human
act folder, reads them back and compares size and SHA-256, and writes the
technical files only when the whole inventory matches on both Dropbox and
Google Drive. It sends nothing to Telegram and writes no publication state.

Dry run first. It reads the source and transfers nothing:

```sh
docker compose --env-file .env.archive \
  -f docker-compose.archive.yml run --rm archive-runner --archive-private-dry-run
```

#### Remote folder layout

Both destinations share one layout. The root is configured per remote
(`APT_ARCHIVE_DROPBOX_ROOT` = `CED/APT-Basilicata`, `APT_ARCHIVE_DRIVE_ROOT` =
`Ced/APT-Basilicata`): the shared CED team folder, never a personal root. The
scraping project is the first folder under it, built into
`private_archive.build_manifest`:

```text
CED/APT-Basilicata/Albo_Pretorio/<YYYY>/<YYYY-MM-DD>_<numero>/<file>.pdf
CED/APT-Basilicata/Albo_Pretorio/<YYYY>/<YYYY-MM-DD>_<numero>/_tecnico/index.json
CED/APT-Basilicata/Albo_Pretorio/<YYYY>/<YYYY-MM-DD>_<numero>/_tecnico/manifest.json
CED/APT-Basilicata/Albo_Pretorio/<YYYY>/<YYYY-MM-DD>_<numero>/_tecnico/.archive-complete.json
```

The date is ISO `YYYY-MM-DD` (act date `cntDataNumeroPap`, fallback publication
date), so folders sort chronologically. PDFs sit directly in the act folder
for human browsing; `_tecnico/` (sorted last) holds the machine data: notice
id, per-file SHA-256 and size, manifest digest and completion marker. The
marker is written there only after size and SHA-256 verification on both
Dropbox and Drive (ADR 0017, ADR 0018). A future scraper (supplier portal,
procurement, transparency) reuses the same CED root and adds its own project
folder under `APT-Basilicata`, for example `Portale_Fornitori`, without
changing the other project's paths.

```sh
docker compose --env-file .env.archive \
  -f docker-compose.archive.yml run --rm archive-runner --archive-private-dry-run
```

Live run, with secrets injected by Infisical:

```sh
export INFISICAL_TOKEN=$(infisical login --method=universal-auth \
  --client-id="$INFISICAL_CLIENT_ID" \
  --client-secret="$INFISICAL_CLIENT_SECRET" --silent --plain)
export INFISICAL_PROJECT_ID=<archive project id>
export INFISICAL_DOMAIN=http://127.0.0.1:8081

docker compose --env-file .env.archive \
  -f docker-compose.archive.yml run --rm archive-runner
```

Without `INFISICAL_TOKEN` the runner uses the `RCLONE_CONFIG_*` values already in
`.env.archive`. Use one secret source per run, never both.

### 6. Legacy packaged-directory smoke test

The older `transfer` profile copies a mounted fixture directory. It stays for
regression checks of the shell harness:

```sh
docker compose --env-file .env.archive \
  -f docker-compose.archive.yml run --rm archive-transfer
```

Expected result: `rclone check --download` reports zero differences for both
Dropbox-shaped and Drive-shaped destinations.

### 7. Stop safely

```sh
docker compose --env-file .env.archive \
  -f docker-compose.archive.yml ps
docker compose --env-file .env.archive \
  -f docker-compose.archive.yml logs --tail=100 infisical
docker compose --env-file .env.archive \
  -f docker-compose.archive.yml down
```

`down` keeps the PostgreSQL and Redis volumes. Do not use `down -v` unless you
intend to delete the Infisical database and have a verified backup.

Production status: the Compose foundation, the Infisical instance, the
`archive-runner` image and the in-memory `rclone rcat` path are verified against
real rclone 1.76.0 local backends, including idempotent reruns and conflict abort.
Real Dropbox and Google Workspace OAuth tokens are still operator input, so no
real cloud transfer has been proven. Do not describe the cloud copy as verified
until those provider tests run.

## Tests for the private archive

```sh
python3 -m unittest tests.test_private_archive -v
```

The suite covers the digest-derived package path, both destinations, the
completion marker, oversize rejection before any `rclone` call, the single-writer
lock, conflict abort without overwrite, partial-failure retry that re-sends only
the missing file, an already-verified notice skipped without a single byte, and
path traversal through hostile notice or filename values.
