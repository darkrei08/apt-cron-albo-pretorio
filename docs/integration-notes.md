# Integration notes — conversion prototype vs existing project knowledge

## Search performed (2026-12-11)
Searched the working tree and repository text for:
`palwelress`, `healthwheel`, `second brain`, `second-brain`, `OCR`,
`ocrmypdf`, `tesseract`, `pymupdf`, `pdfplumber`, `weasyprint`, `pandoc`
(excluding `.git`, generated SVGs, `public/` output and `graphify-out/`).

### Findings
- **No references found** to `palwelress`, `healthwheel`, `second brain` /
  `second-brain`, OCR, or document-conversion tooling anywhere in this
  repository. The only matches were embedded base64 font data in
  `docs/architecture.svg` (false positives).
- Existing neighbouring assets that *are* reusable:
  - `.github/workflows/update-index.yml` — the established pattern for
    scheduled/manual runs, `contents: write`, and committing generated files.
    `convert.yml` follows the same shape with tighter per-job permissions.
  - `apt_cron.py` / `public/index.json` — proves the repo already publishes a
    Markdown/JSON index of documents; the converter's Markdown output is meant
    to feed the same kind of index for an LLM consumer.
  - Local toolchain present on this host: Pandoc 3.1.11, Tesseract 5.5 with
    `ita+eng`, Pillow, `pypdf`, `reportlab`. PyMuPDF is declared in
    `requirements-convert.txt` because it is not preinstalled here.

### Conclusion
No existing conversion code or second-brain integration exists to reuse in
this repository, so the prototype is standalone (`tools/convert.py`).

## Future integration (documented only — not implemented, no invented paths)
- **palwelress / second-brain**: a natural hook is to let the scheduled
  `convert.yml` job drop its `output/markdown/` tree into whatever ingests
  Markdown for the second brain, once such a target exists. Today there is no
  configured destination, URL, or credential for it in this repository, and
  none is invented here.
- **healthwheel**: no coupling point found; treat as an external consumer of
  the same `output/markdown/` artefacts if/when it appears.
- **Cloud OCR/conversion APIs** (future option only): Google Document AI,
  Azure Document Intelligence, or AWS Textract could replace Tesseract for
  complex layouts. They are intentionally *not* used: the prototype must run
  on standard Ubuntu runners with no keys or paid services.

## Scope guard
Nothing in this prototype touches the live archive runner, Dropbox/Drive/Ced
folders, the archive registry, or Docker volumes. Inputs and outputs are
repository-local (`input/` -> `output/` by default, configurable via CLI).

## Starred-repo benchmark (2026-12-11, user's starred repos)
Tested on fixtures/born-digital.pdf + fixtures/scanned.pdf:
- microsoft/markitdown (MIT): light, but table split into loose lines and
  scanned.pdf empty (no OCR). Not sufficient alone.
- docling-project/docling (MIT): good headings and OCR on the scan, but the
  fixture tables come out flattened and cold start is ~30s (model download).
- datalab-to/marker (Apache-2.0 code / OpenRAIL-M model): most accurate in
  general, but heavy model download; kept as future upgrade.
- Our PyMuPDF path: real Markdown tables + font-metric headings + page
  markers on born-digital pages.

Chosen hybrid pipeline in tools/convert.py: PyMuPDF for text-layer pages,
Docling OCR body for image-only pages (Tesseract fallback), one output
shape (frontmatter + `## Pagina N`). MD->PDF stays Pandoc+WeasyPrint.
