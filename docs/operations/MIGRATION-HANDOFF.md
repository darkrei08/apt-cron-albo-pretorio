# Migration Handoff — emergency consolidation 2026-12-16

Written because the development host is unstable and will be replaced. Everything
below is either already off this machine or explicitly listed as a remaining
machine-local dependency.

Machine-readable companion: `docs/operations/RECOVERY-MANIFEST.json`.

## Repository

| Item | Value |
| --- | --- |
| Remote | `https://github.com/darkrei08/apt-cron-albo-pretorio.git` |
| Visibility | public (never commit state, credentials or operator data) |
| Integration branch | `dev` |
| Release branch | `main` (not modified by this consolidation) |
| `origin/dev` baseline | `306bfe6acc4cac3b2b0a0f82d21076bb8bada600` (merge of PR #67) |
| `origin/main` | `64c7aedcc3161a7f53f006a9b55e9f67354ba667` |
| `dev` after this consolidation | `626a25e4ed6307c0a00e1a0f7f852a4ab6d33041` (merge of PR #68, this document) |
| Consolidation branch | `prestaged/dev-20261216-151526` (this document's branch) |

`dev` is the integration baseline and was already in sync with `origin/dev`
(0 ahead, 0 behind) when this audit ran. No change was made to `dev`, `main`,
the release gate, or any release artefact during the audit. This document itself
was later merged into `dev` through PR #68; the SHA above is the `dev` tip at
audit time, not after that merge.

## Preserved Git state

Every unpushed local ref and every recoverable reflog/dangling commit now has a
remote ref with verified SHA correspondence.

| Remote ref | SHA | Content |
| --- | --- | --- |
| `prestaged/recovery/reflog-anchor-20261216-151526` | `0da73efb7366301f059d7a43edbfd6d172ee1801` | synthetic anchor whose 25 parents are every commit reachable only from reflogs or dangling at audit time; the tree holds only `prestaged/RECOVERY-ANCHOR.md` listing them |
| `prestaged/recovery/main-wip-20261216-151526` | `f8cb971adcab64352d8506faa168fd7023a0c4e4` | uncommitted state of `/root/git/personale/apt/cron-albo-pretorio` on `main` + `main` at `58a4622`: `VERSION`, `docs/ci-cd.md`, `docs/validation/release-gate.json`, `graphify-out/graph.json`, untracked `tests/test_release_version_gate.py` |
| `prestaged/snapshot/cron-albo-pretorio--20261216-154500` | `ce100487f42838c3eb2d5148b7cb17bcebfdaaf5` | snapshot taken by the earlier preservation pass |
| `prestaged/untracked/cron-albo-pretorio--20261216-154500` | `5dc59cebdaa4fe6cb4ac19ca6dc150d08596e8a8` | untracked files captured by the earlier preservation pass |
| `prestaged/stash/cron-albo-pretorio--0-20261216-154500` | `2253a63f1d0b596b372c7145f1ad91d7ec9976f6` | `stash@{0}` (ADR 0017/0018 repair before branch correction) |
| `prestaged/stash/cron-albo-pretorio--1-20261216-154500` | `9a01863eee0e95b863f8c8b13606c97143ffda1f` | `stash@{1}` (recovery checkpoint 2026-12-05) |
| `prestaged/worktree/-root-git-personale-apt-cron-albo-pretorio-20261216-163000` | `ff858d2dd78cae57d67b715030647ea219466ad5` | worktree preservation commit produced by the concurrent preservation pass; content overlaps `main-wip` |

Local stash entries still exist and match the two `prestaged/stash/*` refs
byte for byte (`git rev-parse` compared). No stash was dropped, no branch was
deleted, no reset, clean, force push or history rewrite was performed.

### Local branches that need no recovery ref

All three are already reachable from a remote ref, so their objects are
already on GitHub. The branch labels themselves were not pushed, which is
harmless: the commits they point at are ancestors of `origin/dev` and
`origin/main`.

| Local branch | Tip | Contained in |
| --- | --- | --- |
| `docs/archify-readme` | `9250d6d` | `origin/dev` (diagram and README paragraph are merged) |
| `pi-extensible-workflows/6269fb3d-…/bfa9507b59a2d5d2` | `4de5ba4` | `origin/dev` (PR #46 chain) |
| `worktree/emergency` | `58a4622` | `origin/main` (old main), superseded |

Full reconciliation of every local ref against `refs/heads/<branch>` on the
remote found no local-only commits. `main` and the four
`feat/telegram-message-id-ledger*` refs are simply behind their remote
counterparts (verified with `merge-base --is-ancestor`). Details in
`RECOVERY-MANIFEST.json` under `local_branches`.

### Worktrees

| Path | Branch | State at audit |
| --- | --- | --- |
| `/root/git/personale/apt/cron-albo-pretorio` | `main` @ `58a4622` (behind `origin/main` by 31) | dirty, captured as `prestaged/recovery/main-wip-20261216-151526` |
| `/root/.herdr/worktrees/cron-albo-pretorio/dev` | `dev` @ `306bfe6` | clean, 0/0 against `origin/dev` |
| `/root/.herdr/worktrees/cron-albo-pretorio/docs-archify-readme` | `docs/archify-readme` @ `9250d6d` | clean, merged |
| `/root/.herdr/worktrees/cron-albo-pretorio/worktree-emergency` | `prestaged/dev-20261216-151526` | consolidation worktree for this session, clean |
| `/tmp/pr40-fix` | `chore/pr-agent-review` @ `4b64095` | directory removed; entry is prunable; branch is pushed as `origin/chore/pr-agent-review` |

## Non-Git project data

### Private archive registry (was machine-local, now off-host)

The archive registry is the only durable record of which acts were verified and
which failed. The running `dev-archive-runner-1` container does **not** set
`APT_ARCHIVE_STATE_BACKEND`, so the default `local` backend is in use and the
registry lives only in the Docker volume `dev_archive_state`.

| Item | Value |
| --- | --- |
| Volume path | `/var/lib/docker/volumes/dev_archive_state/_data/archive-registry.json` |
| Size | 1 471 011 bytes, 761 notices, 0 secrets (metadata + sha256 digests only) |
| Local snapshot | `/root/backups/cron-albo-pretorio-20261216-151526/` |
| Remote snapshot | `dropbox_archive:/Ced/Albo_Pretorio/_recovery/archive-registry-20261216-151526.json.gz` |
| gzip sha256 | `77c6da712b965af2954691f17fb53cf890d3677fe80cb81e6587f398c93a4795` |
| Verification | `rclone hashsum sha256 --download` on the remote returned the same digest; remote size matches (232 323 bytes) |

The archived documents themselves are already off-host: Dropbox
`dropbox_archive:/Ced/Albo_Pretorio/{2024,2025,2026}` and the Drive
`drive_archive` remote, both written by the runner.

Recovery on the new host:

```
docker volume create dev_archive_state
gzip -dc archive-registry-20261216-151526.json.gz > <volume>/archive-registry.json
```

### Credentials — deliberately not in Git

`.env.archive` (4 114 bytes, mode 0600, git-ignored) holds rclone Dropbox/Drive
tokens, Infisical Universal Auth credentials and the local compose variables. It
ships nowhere in Git. Its variable names are listed in
`.env.archive.example`; real values are re-issued from the Infisical project
referenced there. A copy is needed on the new host, transferred out of band.

### Pi / agent harness memory

`.ai/` markdown is tracked and is authoritative; `.engram/chunks/` is the
committed cache (14 chunks). One local-only chunk
(`.engram/chunks/69808107.jsonl.gz`, 213 bytes, 2026-12-10) is git-ignored and
was **not** preserved. `aimem bootstrap` on the new host rehydrates the local
Engram cache from the committed chunks.

The changelog entry for this session was written to `.ai/changelog.md` directly.
`aimem sync` was **not** run: it exports the local Engram database, and this
repository is public, so a sync must be screened before it is committed.

## Verification on the `origin/dev` baseline

| Gate | Result | Evidence |
| --- | --- | --- |
| `py_compile` (apt_cron, private_archive, publication_state, tools/convert, tests/test_apt_cron) | PASS | local Python 3.13.5, `portal_monitor.py` no longer exists on `dev` |
| `python3 -m unittest discover -s tests -v` | PASS — 267 tests, `OK`, 1 245 s | clean `dev` checkout at `306bfe6`; the docling OCR tests dominate the runtime, no failures and no errors |
| GitHub Actions `CI` + `Quality` | PASS on `651b550` (PR #67 tip) | runs on `feat/dropbox-remote-state`, 2026-12-13T11:36:30Z; no run is recorded on the merge commit `306bfe6` itself |
| GitHub Actions `archive-image` | PASS | PR #68 check: `docker compose --profile private-archive config --quiet`, `Dockerfile.archive` build, entrypoint rejecting partial Infisical config (run 49845933593) |
| Release gate (`docs/validation/release-gate.json`) | HOLD, `go: false`, parts 3-5 BLOCKED | unchanged; not altered by this consolidation |
| Secret scan | PASS by inspection | pushed diffs grepped for credential patterns; `.env.archive` stays ignored |

Explicitly NOT RUN on this host: a new GitHub Actions dispatch of the publish
or backfill workflows, a real Dropbox/Drive upload of a new act from a clean
host, and a fresh-clone reproduction on a second machine. The prior CI runs
cover the same tree.

## Tracked known defects

Filed as GitHub issues, which are the only source of truth for them:

- [#69](https://github.com/darkrei08/apt-cron-albo-pretorio/issues/69) — 37 verified acts flip to `conflict` because the regenerated `README.pdf` differs from the remote object; 38 acts pending.
- [#70](https://github.com/darkrei08/apt-cron-albo-pretorio/issues/70) — `cron-watchdog` fails at "Check last successful publication".
- [#71](https://github.com/darkrei08/apt-cron-albo-pretorio/issues/71) — `reviewer-model` resolves to a model the local gateway does not expose, so `pre-commit` fails.
- [#72](https://github.com/darkrei08/apt-cron-albo-pretorio/issues/72) — duplicated architecture paragraph in `README.md`.

## Open work

Wayfinder map **#50** (portable chronological cloud archive) is open with
children #51-53 (research), #54-56 (grilling) and #57-61 (tasks); map **#24**
is open; #63 (Markdown/PDF conversion prototype) and #41 (hourly publication
status) are open. Open pull requests: **#42** (`fix/report-dry-run-message`
into `main`) and **#40** (`chore/pr-agent-review` into `dev`).

Nothing was closed or merged during this consolidation: no acceptance
criteria were newly satisfied.

## Resume on the new host

```
git clone https://github.com/darkrei08/apt-cron-albo-pretorio.git
cd apt-cron-albo-pretorio
git switch dev
git log -1 --format=%H          # merge of PR #68 is 626a25e4ed6307c0a00e1a0f7f852a4ab6d33041
                                # a later doc-only merge may sit above it; the tree is what matters

python3 -m venv .venv
. .venv/bin/activate
pip install -r requirements-convert.txt     # heavy: pymupdf, docling, weasyprint
python3 -m unittest discover -s tests -v

gh auth login                                # token with repo + workflow
gh pr list --state open
gh issue list --state open --limit 100
```

Private archive runtime (only when resuming archive work):

```
cp .env.archive.example .env.archive && chmod 600 .env.archive
# fill rclone + Infisical values; never commit this file
docker compose -f docker-compose.archive.yml --profile private-archive config --quiet
docker compose -f docker-compose.archive.yml --profile private-archive up -d
# restore the registry into the dev_archive_state volume first (see above)
```

Read-only diagnosis of the CUT-13 regression:

```
cd <worktree on dev>
grep -n "_upload_missing\|_existing_matches\|existing object differs" private_archive.py
```

## Next recommended action

Take the first open issue that is not blocked: [#69](https://github.com/darkrei08/apt-cron-albo-pretorio/issues/69)
for the archive conflict regression. Until it lands, every archive pass
reproduces the same 37 conflicts and no new act becomes verified.
