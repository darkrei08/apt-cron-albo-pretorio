# Document conversion prototype

Bidirectional, pipeline-friendly conversion between Markdown and PDF, with a
GitHub Actions workflow that runs it automatically. Local files only: the
live archive runner (Dropbox/Drive/Ced) is not involved.

## What it does

| Direction | Input | Output | Engine |
|---|---|---|---|
| Markdown -> PDF | every `.md` under `input/`, plus the repo-root `README.md` (default layout) | `output/pdf/<same relative path>.pdf` (`README.pdf` for the root README) | Pandoc + WeasyPrint (fallback: pdflatex/xelatex/wkhtmltopdf) |
| PDF -> Markdown | every `.pdf` under `input/` (attachment PDFs included, subfolders preserved) | `output/markdown/<same relative path>.md` | PyMuPDF text layer first; Tesseract OCR (`ita+eng`, 300 dpi) only on pages without usable text |

PDF -> Markdown details:

- YAML frontmatter: `source_file`, `pages_total`, `ocr_pages`, `generated_with`.
- `## Pagina N` marker at every page break (reading order preserved).
- Headings rebuilt from font size/name metrics (largest bold run -> `#`, …).
- Lists from bullet/number prefixes; tables rebuilt when column alignment
  (born-digital) or consistent 2-column splits (OCR) are detected.
- Deterministic Markdown, no HTML blobs.

Markdown -> PDF preserves headings, lists, tables, code blocks, links and
images, and the result contains extractable text (it is not an image).

## Install

```sh
pip install -r requirements-convert.txt
# system tools (preinstalled on GitHub ubuntu-24.04 runners):
#   pandoc, tesseract-ocr, tesseract-ocr-ita
sudo apt-get install -y tesseract-ocr tesseract-ocr-ita pandoc
```

## Commands

```sh
# both directions (defaults: --input input --output output)
python3 tools/convert.py

# explicit paths / single direction
python3 tools/convert.py --input input --output output
python3 tools/convert.py --input fixtures --output /tmp/out --direction md2pdf
python3 tools/convert.py --input fixtures --output /tmp/out --direction pdf2md
```

Processing is recursive; output names derive from source names; re-running
over unchanged inputs rewrites nothing and creates no duplicates.
Idempotency is a SHA-256 sidecar (`<output>.sha256`) next to each result,
never mtime: a fresh CI checkout stamps every file with checkout time, so
an mtime check would skip a changed README forever.

The repo-root `README.md` lives outside `input/`, so with the default
layout (`--input input`) it is converted explicitly to
`output/pdf/README.pdf`. Images/attachments it references (e.g.
`docs/architecture.svg`) resolve via Pandoc `--resource-path`
(input dir + source dir + repo root). `fixtures/` is converted only when
passed explicitly with `--input fixtures`.

## Folder structure

```
input/                 real inputs (recursive; attachment PDFs included)
README.md              repo root; converted to output/pdf/README.pdf by default
output/pdf/            Markdown -> PDF results
output/markdown/       PDF -> Markdown results
fixtures/              example inputs + generator (separate from input/)
  sample.md            Markdown with table + code
  born-digital.pdf     generated PDF with text layer
  scanned.pdf          generated image-only PDF (OCR path)
  make_fixtures.py     regenerates the two PDFs
tools/convert.py       the converter CLI
requirements-convert.txt
.github/workflows/convert.yml
docs/plan.md           stack choices and verification criteria
docs/integration-notes.md  palwelress/second-brain search + future hooks
```

Regenerate fixtures:

```sh
python3 fixtures/make_fixtures.py
python3 tools/convert.py --input fixtures --output /tmp/out
```

## GitHub Actions triggers

`.github/workflows/convert.yml`:

- `workflow_dispatch` — manual run.
- `push` limited to `input/**`, `README.md`, `tools/convert.py` and the
  workflow itself — new/changed inputs convert automatically.
- Daily `schedule` cron (`17 3 * * *`) — sweeps for anything missed.
- Top-level `permissions: contents: read`; only the job that commits output
  gets `contents: write`.
- Each run uploads `output/` as the `converted-output` artifact, then commits
  `output/` **only if it changed** (`git status --porcelain`), with message
  `chore(convert): refresh converted documents [skip ci]` authored by
  `github-actions[bot]`. Token pushes do not retrigger workflows, and
  `[skip ci]` prevents loops even if a human token is used later.
- No secrets required.

## Known limits

- OCR quality drops on complex multi-column tables, rotated pages, and
  handwriting; the scanned-fixture table is the simple two-column case.
- Heading reconstruction depends on distinct font sizes; documents with a
  single font size come out as plain paragraphs.
- `marker` (datalab-to/marker, Apache-2.0 code / OpenRAIL-M model) and
  OCRmyPDF are documented future upgrades for layout-heavy pages; see
  `docs/integration-notes.md`.
