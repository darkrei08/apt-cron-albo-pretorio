#!/usr/bin/env python3
"""Bidirectional document conversion for automated pipelines.

Markdown -> PDF: every .md under --input becomes a readable/printable PDF
(Pandoc + WeasyPrint/pdflatex), preserving headings, lists, tables, code,
links and images.

PDF -> Markdown: every .pdf under --input becomes structured Markdown for an
LLM consumer: frontmatter (source, page count, OCR pages), headings rebuilt
from font metrics, lists and tables in Markdown, `## Pagina N` at each break.

Text layer first (PyMuPDF); OCR (Tesseract ita+eng on a 300dpi render) only
for pages with no usable text. Recursive, idempotent: unchanged inputs are
not reconverted. See docs/plan.md.
"""

import argparse
import hashlib
import re
import shutil
import subprocess
import sys
from pathlib import Path

OCR_LANG = "ita+eng"
OCR_MIN_CHARS = 200
OCR_DPI = 300
OCR_PSM = "6"

# Repeated boilerplate stamps the source prints on every page ("Documento di
# Consultazione" watermark header): they are not act content, and at ~27 chars
# they used to fake a text layer and skip OCR on fully scanned pages.
_BOILERPLATE_LINES = {"documento di consultazione"}


def _usable_chars(text: str) -> int:
    """Meaningful characters: boilerplate stamp lines do not count."""
    kept = [l for l in text.splitlines() if l.strip().lower() not in _BOILERPLATE_LINES]
    return len("".join(kept).strip())

# ---------------------------------------------------------------------------
# shared helpers
# ---------------------------------------------------------------------------


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _sidecar(target: Path) -> Path:
    return target.with_suffix(target.suffix + ".sha256")


def needs_convert(source: Path, target: Path) -> bool:
    # NOTE: sha256 sidecar, not mtime. A fresh CI checkout stamps every file
    # with the checkout time, so mtime >= target would skip a changed README
    # forever. A missing output/sidecar or a hash mismatch always converts.
    if not target.exists():
        return True
    sidecar = _sidecar(target)
    if not sidecar.exists():
        return True
    return sidecar.read_text(encoding="utf-8").strip() != _sha256(source)


def _stamp(source: Path, target: Path) -> None:
    _sidecar(target).write_text(_sha256(source) + "\n", encoding="utf-8")


# ---------------------------------------------------------------------------
# Markdown -> PDF
# ---------------------------------------------------------------------------


def _pdf_engine() -> str:
    if shutil.which("weasyprint"):
        return "weasyprint"
    if shutil.which("pdflatex"):
        return "pdflatex"
    if shutil.which("xelatex"):
        return "xelatex"
    if shutil.which("wkhtmltopdf"):
        return "wkhtmltopdf"
    raise RuntimeError("no PDF engine found: install weasyprint, pandoc-pdf, or wkhtmltopdf")


def md_to_pdf(source: Path, target: Path, resource_paths=()) -> str:
    engine = _pdf_engine()
    target.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        "pandoc", str(source), "-o", str(target), "--standalone",
        f"--pdf-engine={engine}",
        "-V", "geometry:margin=2.2cm",
    ]
    if resource_paths:
        cmd += ["--resource-path=" + ":".join(str(p) for p in resource_paths)]
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(f"pandoc failed for {source}: {result.stderr.strip()[:500]}")
    head = target.read_bytes()[:4]
    if head != b"%PDF":
        raise RuntimeError(f"{target} is not a PDF (header {head!r})")
    return engine


# ---------------------------------------------------------------------------
# PDF -> Markdown
# ---------------------------------------------------------------------------


def _page_words(page):
    """(x0, y0, x1, y1, text, size, font, flags) tuples, reading order."""
    data = page.get_text("dict")
    words = []
    for block in data.get("blocks", []):
        if block.get("type") != 0:
            continue
        for line in block.get("lines", []):
            for span in line.get("spans", []):
                text = span.get("text", "")
                if text.strip() and text.strip().lower() not in _BOILERPLATE_LINES:
                    words.append((*span["bbox"], text, span.get("size", 0),
                                  span.get("font", ""), span.get("flags", 0)))
    return words


def _heading_level(size, font, body_size, sizes):
    """Map a large/bold run to a Markdown heading level (1 = largest)."""
    if not sizes:
        return None
    bold = "bold" in font.lower() or "black" in font.lower()
    if size >= max(sizes) * 0.98 and size > body_size * 1.15:
        return 1
    if size >= body_size * 1.45:
        return 2
    if size >= body_size * 1.25:
        return 3
    if bold and size >= body_size * 1.1:
        return 4
    return None


def _group_lines(words):
    """Group word spans into lines by vertical overlap; keep column x-starts."""
    lines = []
    for word in sorted(words, key=lambda w: (round(w[1] / 6), w[0])):
        placed = False
        for line in lines:
            if abs(word[1] - line["y"]) < 6:
                line["words"].append(word)
                placed = True
                break
        if not placed:
            lines.append({"y": word[1], "words": [word]})
    for line in lines:
        line["words"].sort(key=lambda w: w[0])
    lines.sort(key=lambda l: l["y"])
    return lines


def _line_text(line):
    return " ".join(w[4].strip() for w in line["words"]).strip()


def _detect_table(lines, texts):
    """Return (start, end, markdown_rows) for the first aligned-column block."""
    # Candidate rows: >=2 words with a repeated second-column x across >=2 rows.
    def columns(line):
        return [w for w in line["words"]]

    candidates = []
    for i, line in enumerate(lines):
        words = columns(line)
        if len(words) >= 2:
            candidates.append((i, round(words[1][0] / 12)))
    if len(candidates) < 2:
        return None
    from collections import Counter

    col, count = Counter(c for _, c in candidates).most_common(1)[0]
    if count < 2:
        return None
    rows_idx = [i for i, c in candidates if c == col]
    start, end = rows_idx[0], rows_idx[-1] + 1
    split = col * 12
    rows = []
    for line in lines[start:end]:
        left = " ".join(w[4] for w in line["words"] if w[0] < split).strip()
        right = " ".join(w[4] for w in line["words"] if w[0] >= split).strip()
        if left or right:
            rows.append((left, right))
    if len(rows) < 2:
        return None
    md = ["| " + " | ".join(rows[0]) + " |", "| --- | --- |"]
    md += ["| " + " | ".join(r) + " |" for r in rows[1:]]
    return start, end, md


_LIST_RE = re.compile(r"^(\s*)([-*•]|\d+[.)])\s+(.*)$")


def _page_markdown(page, page_no):
    words = _page_words(page)
    if _usable_chars(" ".join(w[4] for w in words)) < OCR_MIN_CHARS:
        return None  # caller OCRs
    sizes = sorted({round(w[5]) for w in words if w[5]}, reverse=True)
    body = sizes[-1] if sizes else 12
    lines = _group_lines(words)
    texts = [_line_text(l) for l in lines]
    table = _detect_table(lines, texts)
    out = [f"## Pagina {page_no}", ""]
    in_table = False
    for i, (line, text) in enumerate(zip(lines, texts)):
        if not text:
            continue
        if table and i == table[0]:
            out += table[2] + [""]
            in_table = True
            continue
        if in_table:
            if i < table[1]:
                continue
            in_table = False
        # heading: whole line is one large/bold run
        level = None
        if line["words"]:
            w0 = line["words"][0]
            if all(round(w[5]) == round(w0[5]) for w in line["words"]):
                level = _heading_level(w0[5], w0[6], body, sizes)
        if level:
            out += ["#" * level + " " + text, ""]
            continue
        m = _LIST_RE.match(text)
        if m and m.group(3):
            out.append(f"- {m.group(3).strip()}")
        else:
            out.append(text)
    return "\n".join(out).strip() + "\n"


def _ocr_line_text(png: bytes) -> str:
    proc = subprocess.run(
        ["tesseract", "stdin", "stdout", "-l", OCR_LANG, "--psm", OCR_PSM],
        input=png, capture_output=True,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"tesseract failed: {proc.stderr[:300]!r}")
    return proc.stdout.decode("utf-8", "replace")


def _ocr_page_markdown(page, page_no):
    pix = page.get_pixmap(dpi=OCR_DPI)
    png = pix.tobytes("png")
    text = _ocr_line_text(png)
    lines = [l.rstrip() for l in text.splitlines()]
    # Promote a consistent 2-column run to a Markdown table.
    def split2(line):
        parts = re.split(r"\s{2,}", line.strip())
        return parts if len(parts) == 2 else None

    split_lines = [split2(l) for l in lines]
    out = [f"## Pagina {page_no}", ""]
    i = 0
    while i < len(lines):
        if split_lines[i]:
            j = i
            while j < len(lines) and split_lines[j]:
                j += 1
            if j - i >= 2:
                rows = split_lines[i:j]
                out.append("| " + " | ".join(rows[0]) + " |")
                out.append("| --- | --- |")
                out += ["| " + " | ".join(r) + " |" for r in rows[1:]]
                out.append("")
                i = j
                continue
        if lines[i].strip():
            out.append(lines[i].strip())
        i += 1
    return "\n".join(out).strip() + "\n"


def _docling_markdown(source: Path):
    """Docling conversion (MIT, your starred repo) or None when unavailable.

    Docling OCRs image-only pages itself and keeps headings/lists; the
    caller still owns frontmatter, `## Pagina N` markers, table repair and
    the OCR-page list (detected from the PyMuPDF text layer), so output
    shape is identical to the fallback path.
    """
    try:
        from docling.document_converter import DocumentConverter
    except Exception:
        return None
    try:
        result = DocumentConverter().convert(str(source))
        text = result.document.export_to_markdown()
        return text if text and text.strip() else None
    except Exception:
        return None


def _split_docling_pages(text, pages_total):
    """Best-effort per-page split of Docling output on form-feed/page breaks."""
    if pages_total <= 1:
        return [text.strip() + "\n"] if text.strip() else []
    parts = [p.strip() for p in text.split("\x0c") if p.strip()]
    if len(parts) == pages_total:
        return [p + "\n" for p in parts]
    return [text.strip() + "\n"] if text.strip() else []


def pdf_to_markdown(source: Path, target: Path) -> dict:
    import fitz  # PyMuPDF (declared in requirements-convert.txt)

    doc = fitz.open(source)
    pages_total = len(doc)
    # Pages without a usable text layer are the OCR pages, whichever engine
    # actually performs the OCR (Docling internally, or Tesseract fallback).
    # Boilerplate-only pages (watermark stamp over a scan) count as OCR pages.
    ocr_pages = [
        i for i, page in enumerate(doc, start=1)
        if _usable_chars(page.get_text()) < OCR_MIN_CHARS
    ]
    # Hybrid pipeline (benchmarked on fixtures 2026-12-11):
    # - born-digital pages -> PyMuPDF path (real Markdown tables, font-metric
    #   headings, list detection; Docling flattens these fixture tables).
    # - image-only (OCR) pages -> Docling body when available (layout-aware
    #   OCR beats raw Tesseract lines), else Tesseract fallback.
    # One output shape either way: frontmatter + `## Pagina N` markers.
    engine = "pymupdf+docling-ocr" if ocr_pages else "pymupdf"
    docling_pages = _split_docling_pages(_docling_markdown(source) or "", pages_total) if ocr_pages else []
    chunks = []
    for index, page in enumerate(doc, start=1):
        rendered = _page_markdown(page, index)
        if rendered is None:
            body = docling_pages[index - 1].strip() if index - 1 < len(docling_pages) else ""
            if body:
                rendered = f"## Pagina {index}\n\n{body}\n"
            else:
                engine = "pymupdf+tesseract"
                rendered = _ocr_page_markdown(page, index)
        chunks.append(rendered)
    frontmatter = (
        "---\n"
        f"source_file: {source.name}\n"
        f"pages_total: {pages_total}\n"
        f"ocr_pages: {ocr_pages}\n"
        f"generated_with: tools/convert.py ({engine})\n"
        "---\n\n"
    )
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(frontmatter + "\n".join(chunks), encoding="utf-8")
    return {"pages_total": pages_total, "ocr_pages": ocr_pages, "engine": engine}


# ---------------------------------------------------------------------------
# driver
# ---------------------------------------------------------------------------


def _md_sources(input_dir: Path):
    """Markdown sources for md2pdf, in stable order.

    Everything under --input, plus the repository-root README.md when the
    default layout is used (input dir is a direct child named ``input`` of
    the cwd and README.md sits next to it): the root README lives outside
    ``input/`` so a plain rglob of ``input/`` silently produced 0 files and
    no ``output/pdf/README.pdf``. Deduped; ``fixtures/`` is never pulled in
    unless it is itself the --input dir.
    """
    sources = [p for p in sorted(input_dir.rglob("*.md"))
               if "_pdf" not in p.parts and p != input_dir / "output"]
    root_readme = input_dir.parent / "README.md" if input_dir.parent != input_dir else None
    if root_readme is not None and root_readme.is_file() and root_readme not in sources:
        if input_dir.name == "input" and root_readme.parent == input_dir.parent:
            sources.append(root_readme)
    return sources


def _resource_paths(input_dir: Path, source: Path):
    paths = [input_dir, source.parent, input_dir.parent]
    seen, out = set(), []
    for p in paths:
        if p not in seen:
            seen.add(p)
            out.append(p)
    return out


def convert_tree(input_dir: Path, output_dir: Path, direction: str) -> dict:
    stats = {"md2pdf": 0, "pdf2md": 0, "skipped": 0, "errors": []}
    if direction in ("both", "md2pdf"):
        for source in _md_sources(input_dir):
            try:
                rel = source.relative_to(input_dir).with_suffix(".pdf")
            except ValueError:  # root README.md: lives next to input/, not inside it
                rel = Path(source.name).with_suffix(".pdf")
            target = output_dir / "pdf" / rel
            if not needs_convert(source, target):
                stats["skipped"] += 1
                continue
            try:
                md_to_pdf(source, target, _resource_paths(input_dir, source))
                _stamp(source, target)
                stats["md2pdf"] += 1
            except Exception as error:  # noqa: BLE001 - report, keep going
                stats["errors"].append(f"{source}: {error}")
    if direction in ("both", "pdf2md"):
        for source in sorted(input_dir.rglob("*.pdf")):
            rel = source.relative_to(input_dir).with_suffix(".md")
            target = output_dir / "markdown" / rel
            if not needs_convert(source, target):
                stats["skipped"] += 1
                continue
            try:
                pdf_to_markdown(source, target)
                _stamp(source, target)
                stats["pdf2md"] += 1
            except Exception as error:  # noqa: BLE001
                stats["errors"].append(f"{source}: {error}")
    return stats


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--input", default="input", help="input directory (default: input)")
    parser.add_argument("--output", default="output", help="output directory (default: output)")
    parser.add_argument("--direction", choices=("both", "md2pdf", "pdf2md"), default="both",
                        help="conversion direction (default: both)")
    args = parser.parse_args(argv)
    input_dir, output_dir = Path(args.input), Path(args.output)
    if not input_dir.is_dir():
        print(f"input directory not found: {input_dir}", file=sys.stderr)
        return 2
    stats = convert_tree(input_dir, output_dir, args.direction)
    print(
        f"md2pdf={stats['md2pdf']} pdf2md={stats['pdf2md']} "
        f"skipped_unchanged={stats['skipped']} errors={len(stats['errors'])}"
    )
    for error in stats["errors"]:
        print(f"ERROR {error}", file=sys.stderr)
    return 1 if stats["errors"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
