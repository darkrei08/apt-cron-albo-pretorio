# 0015 — GitHub Actions as sole publisher

- Status: accepted
- Supersedes: [ADR 0014](0014-production-credential-override-and-destination-channel.md) item 4 and the issue 26 decision for two active schedulers; all other ADR 0014 credential and channel decisions remain in force
- Decision record: [Define the shared-state protocol for the two production schedulers](https://github.com/darkrei08/apt-cron-albo-pretorio/issues/38)

## Context

The operator selected `herdr`, GitHub Pages and `darkrei08` in issue 26, with GitHub Actions at minute
`0` and a host cron at minute `15` publishing to the same Destination channel. That protocol required
a shared committed state file, but runtime state carries fingerprints, cached links and sent-document
records, which must not be committed. The operator then decided that if the local cron is superseded
by GitHub Actions, GitHub Actions should remain the only scheduler. A single publisher removes the
duplicate-publication condition without a second state owner.

## Decision

1. **Single publisher.** GitHub Actions is the only scheduler and the only publisher. The host cron is
   not installed, activated or documented as an active publisher. No host-local publication job may
   be enabled while this ADR stands.
2. **Ephemeral notice state and durable delivery index.** The scheduled workflow seeds
   `APT_STATE_PATH` from committed `public/index.json` and `public/telegram-index.json` into a
   runner-local temporary file. Manual archive backfill seeds from `public/telegram-index.json` only,
   so an act in the generated index is not mistaken for a Telegram delivery. A notice the Telegram
   index tracks takes its delivered PDFs from that index, so an upload that failed after the index was
   rebuilt stays pending. Runtime notice state is
   never committed; `public/telegram-index.json` is a generated delivery-reference artifact, not
   runtime state. The workflow exports it after live runs, including partial failures, before trying
   to commit. A report-only dry run seeds a scratch state under the runner temp directory and exports
   and commits nothing, so delivery state is read-only for that path. A runner lost after Telegram
   accepts a send but before its state write still leaves the
   unavoidable response-loss duplicate case.
3. **Commit ownership.** GitHub Actions commits generated `public/index.*`,
   `public/telegram-index.json` and `reports/**/*.md` with the repository `GITHUB_TOKEN`. It does not
   commit runtime notice state. Concurrency remains `cancel-in-progress: false`.
4. **Recovery boundary.** `publication_state.py` seeds and exports delivery state. The scheduled job
   uses both committed indexes; manual archive backfill uses the Telegram index only. A live run
   resyncs the checkout to the tip of the ref it publishes on (`$GITHUB_REF_NAME`, the default branch
   for the hourly schedule) after taking the concurrency slot, so a queued run seeds from committed
   progress rather than the commit it was queued on. That resync and the later commit both work from
   the shallow clone `actions/checkout` creates, because the new commit is pushed directly on top of
   the fetched tip. The manual `workflow_dispatch` defaults to archive dry-run; live archive publication
   requires the exact confirmation `PUBLISH_ARCHIVE_TO_DESTINATION` and is never scheduled.
5. **Unchanged.** Telegram profile and credentials, Destination-channel classification, HTML message
   layout, published field set, captions, document upload bounds and exit codes are unchanged. ADR 0014
   remains the record for credential names and channel classification.

## Evidence

- Operator decision in issue 38: GitHub Actions remains the sole scheduler; the local cron is no longer
  needed if superseded by Actions.
- `.github/workflows/update-index.yml` is the only workflow with a `schedule` trigger and already owns
  index and report commits.
- `publication_state.py` seeds state from both generated indexes for scheduled runs, or from the
  Telegram delivery index alone for archive backfill; it exports successful message IDs.
- `apt_cron.py` records Telegram response IDs into the runner-local state supplied by
  `APT_STATE_PATH`.

## Consequences

- Duplicate publication from two schedulers is removed structurally: one scheduler, one publisher and
  one runner-local state file. The committed Telegram index permits resuming an archive after normal
  failures without duplicating indexed sends.
- Runtime fingerprints, cached links and sent-document state are not committed; only the generated
  public cross-index of Telegram message IDs is committed.
- The release gate remains `HOLD`. Credential rotation, current HTML validation and operator evidence
  are separate operator gates.
- Rollback keeps published report history intact; reverting the workflow is a new reviewed change, not
  an automatic cleanup.
