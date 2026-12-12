# Archive completeness probe 2026-12-05

Read-only probe of the official APT Basilicata filter and attachment endpoints. No Telegram credentials were used, no message was sent, no state or public index was written, and no archive backfill was executed in live mode.

## Method

- Source: `POST https://siopi.publisys.it/kapi-aptbasilicata/api/pap/filter?page=<page>&size=100`.
- Criteria: the repository's `apt_cron.notice_query(..., archive=True)` with `cntNaturaAtto=200152`, no publication-window criteria, non-empty external status, and non-empty PAP year/number.
- Pages: 0 through `totalPages - 1`; the source reported `totalPages=8` on every page.
- Attachments: `GET https://siopi.publisys.it/kapi-aptbasilicata/api/pap/files/<id>` once for every returned notice.
- Code path: `apt_cron.UrllibTransport`, `notice_query`, `parse_source_response`, and the repository's attachment response shape.
- The repository's credential-free command `APT_PAGE_SIZE=100 APT_STATE_PATH=<temporary path> python3 apt_cron.py --backfill --dry-run` also completed successfully and reported 752 notices and 44 pending documents.

## Results

| Check | Result |
| --- | ---: |
| Pages requested | 8 |
| Notices returned | 752 |
| Unique notice IDs | 752 |
| Duplicate IDs | 0 |
| Missing IDs | 0 |
| PAP years | 2024, 2025, 2026 |
| RPAP years | 2024, 2025, 2026 |
| Missing RPAP tuple fields (`cntAnnoNumeroRpap`, `otypeId`, `cntNumeroRpap`) | 0 |
| Invalid publication dates | 0 |
| Missing publication dates | 0 |
| Publication range | 2024-05-03 through 2026-12-04 |
| Adjacent source-date inversions | 0 |
| Publication-date groups with more than one notice | 188 |
| Largest same-date group | 15 notices |
| Attachment endpoint errors | 0 |
| Notices with a PDF `documentoUnico` | 22 |
| Notices with no PDF `documentoUnico` | 730 |
| Downloadable files per notice | 0 for 730; 1 for 22 |
| Downloadable PDF files in this snapshot | 44 |

The current generated Telegram ledger contains 752 notice keys with text records and 46 document records. This is delivery evidence, not proof that every historical source file is currently available: the ledger can include files from earlier notice versions, and the archive package must compare its own manifest with the source response.

## Identity and ordering findings

All sampled/current notices have the three RPAP fields populated. The source's `otypeId` is numeric (`6500` for the sampled current notice), while `cntNaturaAttoLabel` carries the human-readable value (`Delibera del Direttore Generale`). Therefore `otypeId` alone cannot be used as the folder name shown in issue #51. A stable folder-name rule must use the source label with sanitisation, or define and test an explicit ID-to-label mapping.

The source is newest-first by publication date in this snapshot, with no adjacent date inversion. Same-day ties are common, so a deterministic tie-breaker remains required. The current publisher reverses source order before sorting by publication date; this preserves reverse source order within equal-date groups. That is a publication-order rule, not evidence that the source exposes a total chronological order.

All 752 notices have a stable source `id` and complete RPAP tuple fields in this snapshot. This does not prove that RPAP values are unique across the full corpus; uniqueness must be checked before using the tuple as a directory identity.

## Attachment and resumption findings

A successful attachment response with no `documentoUnico` and no files is distinct from an HTTP/API error. The snapshot had 730 such notices and zero endpoint errors. The archive must record this as an explicit unavailable/none-advertised outcome rather than silently treating it as a transferred package.

The existing Telegram ledger provides per-notice text/document message IDs but does not provide source-byte hashes. It cannot replace a private archive manifest or prove completeness of a future package. The private archive must retain the source response, expected file list and hashes per notice/fingerprint, then resume only unresolved destination/file pairs.

## Evidence and limits

- Official API documentation: `https://siopi.publisys.it/kapi-aptbasilicata/v3/api-docs`.
- Repository API and state implementation: `README.md`, `apt_cron.py`, `publication_state.py`.
- Prior read-only probe: `docs/validation/archive-probe-2026-11-26.md` reported 748 notices through 2026-11-26; the current probe reports four additional notices through 2026-12-04.
- The probe did not download document bytes, verify remote file hashes, or test Telegram delivery. It also did not establish RPAP tuple uniqueness or historical revision identity beyond the returned source IDs.

## Decision status

This evidence resolves the source-snapshot part of issue #52 but leaves attachment completeness, tuple uniqueness, revision semantics and provider-independent archive verification open. Issue #52 should remain open and should not receive `ready-for-agent` until those gaps have bounded acceptance tests.
