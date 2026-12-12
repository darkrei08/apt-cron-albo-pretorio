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
import glob
import hashlib
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

OCR_LANG = "ita+eng"
OCR_MIN_CHARS = 200
OCR_DPI = 300
# PSM 3 (auto segmentation): with TSV word boxes the caller reconstructs
# reading order per column. PSM 6 assumed one uniform block and read
# left/right page columns across each other, line by line.
OCR_PSM = "3"
# Bump when layout/OCR logic changes output shape: old sidecars/registry
# fingerprints stop matching, so derived files regenerate exactly once.
CONVERTER_VERSION = "3"
MARKDOWN_SCHEMA = "1"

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


_ENV_COMPONENTS = None


def _dist_version(name):
    try:
        from importlib.metadata import version
        return version(name)
    except Exception:
        return None


def _tesseract_version():
    try:
        proc = subprocess.run(["tesseract", "--version"], capture_output=True, text=True, timeout=10)
        first = (proc.stdout or proc.stderr).splitlines()[0].strip()
        return first or "missing"
    except Exception:
        return "missing"


def _tessdata_digests():
    """Per-language tessdata sha256 (short), or 'missing' when not found."""
    import os as _os
    out = {}
    for lang in OCR_LANG.split("+"):
        hits = []
        prefix = _os.environ.get("TESSDATA_PREFIX")
        if prefix:
            hits += glob.glob(f"{prefix.rstrip('/')}/*{lang}.traineddata")
            hits += glob.glob(f"{prefix.rstrip('/')}/{lang}.traineddata")
        for pattern in (
            f"/usr/share/tesseract-ocr/*/tessdata/{lang}.traineddata",
            f"/usr/share/tessdata/{lang}.traineddata",
            f"/usr/local/share/tessdata/{lang}.traineddata",
        ):
            hits += glob.glob(pattern)
        if not hits:
            out[lang] = "missing"
        else:
            out[lang] = _sha256(Path(sorted(hits)[0]))
    return out


def _env_components():
    """Output-affecting environment versions, computed once per process."""
    global _ENV_COMPONENTS
    if _ENV_COMPONENTS is None:
        docling = _dist_version("docling")
        try:
            pandoc = subprocess.run(["pandoc", "--version"], capture_output=True, text=True, timeout=10)
            pandoc_v = (pandoc.stdout or "").splitlines()[0].strip() if pandoc.stdout else "missing"
        except Exception:
            pandoc_v = "missing"
        try:
            engine = _pdf_engine()
        except Exception:
            engine = "missing"
        _ENV_COMPONENTS = {
            "pymupdf": _dist_version("pymupdf") or "missing",
            "tesseract": _tesseract_version(),
            "tessdata": _tessdata_digests(),
            "docling": docling or "absent",
            "docling_models": "default" if docling else "absent",
            "pandoc": pandoc_v,
            "pdf_engine": engine,
            "convert_py_sha256": _sha256(Path(__file__)),
        }
    return _ENV_COMPONENTS


def _fingerprint_components(source_sha256: str) -> dict:
    env = _env_components()
    return {
        "source_sha256": source_sha256,
        "converter": CONVERTER_VERSION,
        "schema": MARKDOWN_SCHEMA,
        "pymupdf": env["pymupdf"],
        "tesseract": env["tesseract"],
        "tessdata": env["tessdata"],
        "ocr_lang": OCR_LANG,
        "ocr_dpi": OCR_DPI,
        "ocr_psm": OCR_PSM,
        "ocr_preprocess": "none",
        "layout": f"recurring-gap-v{CONVERTER_VERSION}",
        "docling": env["docling"],
        "docling_models": env["docling_models"],
        "pandoc": env["pandoc"],
        "pdf_engine": env["pdf_engine"],
        "convert_py_sha256": env["convert_py_sha256"],
    }


def conversion_fingerprint(source_sha256: str) -> str:
    """Content-addressed identity of one conversion (source + config).

    Canonical JSON (sorted keys) over every output-affecting dependency;
    unavailable optional engines are recorded explicitly ('absent' /
    'missing'), never silently omitted.
    """
    payload = json.dumps(_fingerprint_components(source_sha256), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode()).hexdigest()


def conversion_fingerprint_for_sources(pairs) -> str:
    """Fingerprint for a set of sources given as (name, sha256) pairs."""
    joined = "\n".join(f"{name}:{sha}" for name, sha in sorted(pairs))
    return conversion_fingerprint(hashlib.sha256(joined.encode()).hexdigest())


def needs_convert(source: Path, target: Path) -> bool:
    # NOTE: fingerprint sidecar, not mtime. A fresh CI checkout stamps every
    # file with the checkout time, so mtime >= target would skip a changed
    # README forever. A missing output/sidecar or a fingerprint mismatch
    # (source bytes OR converter/OCR config changed) always converts.
    # Legacy sidecars hold a bare source sha256: they never match, so old
    # conversions regenerate once and then are cached by fingerprint.
    if not target.exists():
        return True
    sidecar = _sidecar(target)
    if not sidecar.exists():
        return True
    return sidecar.read_text(encoding="utf-8").strip() != conversion_fingerprint(_sha256(source))


def _stamp(source: Path, target: Path) -> None:
    _sidecar(target).write_text(conversion_fingerprint(_sha256(source)) + "\n", encoding="utf-8")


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
    """Group word spans into lines by vertical centre proximity.

    Word tops shift within a real line (ascenders/descenders), and a
    growing union interval snowballs into adjacent lines; centres are
    stable: same-line centres differ by a fraction of the median word
    height, neighbouring lines by a full line pitch.
    """
    heights = sorted(w[3] - w[1] for w in words if w[3] > w[1])
    tol = heights[len(heights) // 2] * 0.5 if heights else 6.0
    lines = []  # each: {"center","y","words"}
    for word in sorted(words, key=lambda w: ((w[1] + w[3]) / 2, w[0])):
        center = (word[1] + word[3]) / 2
        placed = None
        for line in lines:
            if abs(center - line["center"]) <= tol:
                placed = line
                break
        if placed is None:
            lines.append({"center": center, "y": word[1], "words": [word]})
        else:
            placed["words"].append(word)
            n = len(placed["words"])
            placed["center"] += (center - placed["center"]) / n
            placed["y"] = min(placed["y"], word[1])
    for line in lines:
        line["words"].sort(key=lambda w: w[0])
    lines.sort(key=lambda l: l["y"])
    return lines


def _line_text(line):
    return " ".join(w[4].strip() for w in line["words"]).strip()


def _column_buckets(words, gutters):
    """Words per column segment; words crossing a gutter are 'full'."""
    buckets = [[] for _ in range(len(gutters) + 1)] + [[]]
    for w in words:
        for i, (gx0, gx1) in enumerate(gutters):
            if gx0 < w[2] and w[0] < gx1 and not (w[2] <= gx0 or w[0] >= gx1):
                buckets[-1].append(w)
                break
        else:
            idx = sum(1 for gx0, gx1 in gutters if w[0] >= gx1)
            buckets[idx].append(w)
    return buckets


def _find_gutters(words, width):
    """Recurring wide gaps between segments on the same lines.

    A page projection fails when a full-width heading crosses the middle,
    so gutters are found per line instead: gaps wider than 4% of the
    page, centred in the 20-80% band (unequal columns included),
    recurring on >=3 lines. Every resulting segment must carry >=3
    lines; deficient gutters are dropped (merged) until that holds.
    Words crossing a band belong to no column (full-width lines).
    """
    if not width or len(words) < 6:
        return []
    from collections import defaultdict
    hits = defaultdict(list)  # 5% midpoint bin -> [(gap_x0, gap_x1)]
    for line in _group_lines(words):
        ws = sorted(line["words"], key=lambda w: w[0])
        for prev, nxt in zip(ws, ws[1:]):
            gap_w = nxt[0] - prev[2]
            mid = (prev[2] + nxt[0]) / 2
            if gap_w >= width * 0.04 and width * 0.20 <= mid <= width * 0.80:
                hits[int(mid / (width * 0.05))].append((prev[2], nxt[0]))
    gutters = []
    for b in sorted(hits):
        gaps = hits[b]
        if len(gaps) < 3:
            continue
        # Intersection of the recurring gaps: the band common to every
        # occurrence, so no segment span crosses it by a few units.
        gx0 = max(g[0] for g in gaps)
        gx1 = min(g[1] for g in gaps)
        if width * 0.03 <= gx1 - gx0 <= width * 0.20:
            if not gutters or gx0 >= gutters[-1][1]:
                gutters.append((gx0, gx1))
    while gutters:
        buckets = _column_buckets(words, gutters)[:-1]
        counts = [len(_group_lines(b)) for b in buckets]
        if all(c >= 3 for c in counts):
            break
        # Drop the gutter next to the most deficient segment.
        worst = counts.index(min(counts))
        gutters.pop(worst if worst < len(gutters) else len(gutters) - 1)
    return gutters


def _find_gutter(words, width):
    gutters = _find_gutters(words, width)
    return gutters[0] if gutters else None


def _column_segments(words, width):
    """Split global lines at gutters -> [(y, bucket-or-'full', line)].

    A global line is cut only where a word gap covers a gutter band
    (two column segments sharing a baseline). A line crossing a band
    without such a gap is a full-width heading/footer and stays whole
    in the 'full' bucket, in its vertical position.
    """
    gutters = _find_gutters(words, width)
    if not gutters:
        return [], []
    segments = []
    for line in _group_lines(words):
        ws = sorted(line["words"], key=lambda w: w[0])
        pieces, cur = [[]], ws[:]
        # cut points: between consecutive words spanning a gutter band
        cuts = set()
        for i, (a, b) in enumerate(zip(ws, ws[1:])):
            if any(a[2] < gx1 and b[0] > gx0 and (b[0] - a[2]) >= (gx1 - gx0) * 0.5
                   for gx0, gx1 in gutters):
                cuts.add(i)
        if not cuts:
            crossed = any(w[0] < gx1 and w[2] > gx0 and ws[0][0] < gx0 and ws[-1][2] > gx1
                          for gx0, gx1 in gutters for w in ws)
            idx = "full" if crossed else sum(1 for gx0, gx1 in gutters if ws[0][0] >= gx1)
            segments.append((line["y"], idx, line))
            continue
        start = 0
        for cut in sorted(cuts) + [len(ws) - 1]:
            piece = ws[start:cut + 1]
            start = cut + 1
            if not piece:
                continue
            idx = sum(1 for gx0, gx1 in gutters if piece[0][0] >= gx1)
            segments.append((line["y"], idx, {"y": line["y"], "words": piece}))
    segments.sort(key=lambda s: s[0])
    return gutters, segments


def _reading_lines(words, width):
    """Lines in reading order: full-width lines in place, columns blockwise.

    Consecutive column segments are emitted column by column (left to
    right); a full-width line flushes the pending blocks and keeps its
    own vertical position.
    """
    gutters, segments = _column_segments(words, width)
    if not gutters:
        return _group_lines(words)
    out, pending = [], {i: [] for i in range(len(gutters) + 1)}
    def flush():
        for i in pending:
            out.extend(pending[i]); pending[i] = []
    for _y, idx, line in segments:
        if idx == "full":
            flush(); out.append(line)
        else:
            pending[idx].append(line)
    flush()
    return out


def _is_prose_columns(words, width) -> bool:
    """True when both sides read as prose columns, not a 2-column table.

    Prose: >=3 lines per side averaging >=3 tokens per line. Table cells
    fail the token average, so genuine tables keep the table path below.
    """
    gutters, segments = _column_segments(words, width)
    if not gutters:
        return False
    sides = [[ln for _y, idx, ln in segments if idx == i] for i in range(len(gutters) + 1)]
    for lines in sides:
        if len(lines) < 3:
            return False
        tokens = sum(len(w[4].split()) for line in lines for w in line["words"])
        if tokens / len(lines) < 3:
            return False
    return True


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
    # Split at the real median second-column x, not the rounded bin:
    # col*12 can overshoot (430 -> 432) and pull the amount cell left.
    xs = sorted(lines[i]["words"][1][0] for i in rows_idx)
    split = xs[len(xs) // 2]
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
    if _is_prose_columns(words, page.rect.width):
        lines = _reading_lines(words, page.rect.width)
        table = None
    else:
        lines = _group_lines(words)
        table = _detect_table(lines, [_line_text(l) for l in lines])
    texts = [_line_text(l) for l in lines]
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


def _ocr_words(png: bytes):
    """Tesseract TSV word boxes as (x0, y0, x1, y1, text, ...) tuples."""
    proc = subprocess.run(
        ["tesseract", "stdin", "stdout", "-l", OCR_LANG, "--psm", OCR_PSM, "tsv"],
        input=png, capture_output=True,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"tesseract failed: {proc.stderr[:300]!r}")
    words = []
    # Manual split, NOT csv: a word whose text starts with a quote char
    # (e.g. `"D.Lgs.`) makes a CSV reader swallow following rows into
    # that field. TSV here is one record per line, text in the last field.
    for raw in proc.stdout.decode("utf-8", "replace").splitlines()[1:]:
        parts = raw.split("\t", 11)
        if len(parts) < 12 or parts[0] != "5" or not parts[11].strip():
            continue
        try:
            conf = float(parts[10] or -1)
            left, top = int(parts[6]), int(parts[7])
            width, height = int(parts[8]), int(parts[9])
        except ValueError:
            continue
        if conf < 0:
            continue
        # w[5] carries OCR confidence here (unused slot for OCR words)
        words.append((left, top, left + width, top + height, parts[11].strip(), conf, "", 0))
    return words


def _ocr_page_markdown(page, page_no):
    """OCR one page -> (markdown, warning-or-None).

    Warning when extraction is unreliable (no words at all, or mean
    confidence <50): rotated scans and stamps land here. The text is
    still emitted, but callers must surface the warning instead of
    silently claiming a correct reconstruction.
    """
    pix = page.get_pixmap(dpi=OCR_DPI)
    words = _ocr_words(pix.tobytes("png"))
    warning = None
    if not words:
        warning = f"pagina {page_no}: OCR senza testo (possibile rotazione o scansione illeggibile)"
    elif sum(w[5] for w in words) / len(words) < 50:
        warning = f"pagina {page_no}: OCR a bassa confidenza media (<50)"
    out = [f"## Pagina {page_no}", ""]
    for line in _reading_lines(words, pix.width):
        text = _line_text(line)
        if not text:
            continue
        m = _LIST_RE.match(text)
        out.append(f"- {m.group(3).strip()}" if m and m.group(3) else text)
    return "\n".join(out).strip() + "\n", warning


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
    """Per-page split of Docling output on form-feed page breaks.

    Attribution is all-or-nothing: only an exact positional split (one
    part per page, blanks preserved) is trusted. Any mismatch returns []
    so the caller falls back to per-page Tesseract instead of assigning
    the whole-document text to the first OCR page (which also duplicated
    born-digital page content). Docling's markdown export normally emits
    no page breaks, so the fallback is the common path until Docling is
    run per page with real provenance.
    """
    if pages_total <= 1:
        return [text.strip() + "\n"] if text.strip() else []
    parts = text.split("\x0c")
    if len(parts) != pages_total:
        return []
    return [p.strip() + "\n" if p.strip() else "" for p in parts]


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
    chunks, layout_warnings = [], []
    for index, page in enumerate(doc, start=1):
        rendered = _page_markdown(page, index)
        if rendered is None:
            body = docling_pages[index - 1].strip() if index - 1 < len(docling_pages) else ""
            if body:
                rendered = f"## Pagina {index}\n\n{body}\n"
            else:
                engine = "pymupdf+tesseract"
                rendered, warning = _ocr_page_markdown(page, index)
                if warning:
                    layout_warnings.append(warning)
        chunks.append(rendered)
    frontmatter = (
        "---\n"
        f"source_file: {source.name}\n"
        f"pages_total: {pages_total}\n"
        f"ocr_pages: {ocr_pages}\n"
        f"generated_with: tools/convert.py ({engine})\n"
        f"conversion_fingerprint: {conversion_fingerprint(_sha256(source))}\n"
    )
    if layout_warnings:
        frontmatter += "layout_warnings:\n" + "".join(f"  - {w}\n" for w in layout_warnings)
    frontmatter += "---\n\n"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(frontmatter + "\n".join(chunks), encoding="utf-8")
    return {"pages_total": pages_total, "ocr_pages": ocr_pages, "engine": engine,
            "layout_warnings": layout_warnings}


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
