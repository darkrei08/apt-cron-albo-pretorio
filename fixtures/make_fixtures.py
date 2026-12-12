#!/usr/bin/env python3
"""Generate the conversion fixtures deterministically (no reserved material).

- born-digital.pdf: real text layer (PyMuPDF), heading/list/table text, 2 pages.
- scanned.pdf: page rendered to an image and embedded in a PDF with NO text
  layer, so the converter must OCR it. Mirrors the born-digital content.
"""
import sys
from pathlib import Path

import fitz  # PyMuPDF

HERE = Path(__file__).parent

TITLE = "Relazione di prova"
BODY = [
    "Questo documento nasce digitale e contiene testo estraibile.",
    "Serve a verificare heading, elenchi e tabelle in Markdown.",
]
ITEMS = ["Primo punto dell'elenco", "Secondo punto dell'elenco"]
TABLE = [("Capitolo", "Importo"), ("Alpha", "100"), ("Beta", "250")]

# Two-column regression corpus (OCR-02): a full-width heading over two
# prose columns that share the same baselines. Reading order must emit
# the whole left column before the right one, never alternating lines.
COL_LEFT = [
    "Alpha riga uno sinistra continua",
    "Alpha riga due sinistra continua",
    "Alpha riga tre sinistra chiude",
]
COL_RIGHT = [
    "Beta riga uno destra inizia qui",
    "Beta riga due destra continua",
    "Beta riga tre destra chiude",
]


def draw_born_digital(path: Path) -> None:
    doc = fitz.open()
    page = doc.new_page(width=595, height=842)  # A4
    page.insert_text((72, 100), TITLE, fontsize=22, fontname="hebo")  # bold large
    y = 140
    for line in BODY:
        page.insert_text((72, y), line, fontsize=12, fontname="helv")
        y += 22
    y += 10
    for item in ITEMS:
        page.insert_text((90, y), f"- {item}", fontsize=12, fontname="helv")
        y += 22
    y += 14
    for left, right in TABLE:
        page.insert_text((72, y), left, fontsize=12, fontname="helv")
        page.insert_text((300, y), right, fontsize=12, fontname="helv")
        y += 22
    # Second page proves the `## Pagina N` marker.
    page2 = doc.new_page(width=595, height=842)
    page2.insert_text((72, 100), "Seconda pagina", fontsize=18, fontname="hebo")
    page2.insert_text((72, 140), "Testo della seconda pagina.", fontsize=12, fontname="helv")
    doc.save(path)
    doc.close()


def draw_scanned(path: Path) -> None:
    tmp = fitz.open()
    page = tmp.new_page(width=595, height=842)
    page.insert_text((72, 100), TITLE, fontsize=22, fontname="hebo")
    y = 140
    for line in BODY:
        page.insert_text((72, y), line, fontsize=12, fontname="helv")
        y += 22
    y += 14
    for left, right in TABLE:
        page.insert_text((72, y), left, fontsize=12, fontname="helv")
        page.insert_text((320, y), right, fontsize=12, fontname="helv")
        y += 22
    pix = page.get_pixmap(dpi=200)
    tmp.close()

    doc = fitz.open()
    page = doc.new_page(width=595, height=842)
    page.insert_image(page.rect, pixmap=pix)
    doc.save(path)
    doc.close()


def draw_two_column(path: Path, scanned: bool) -> None:
    doc = fitz.open()
    page = doc.new_page(width=595, height=842)  # A4
    page.insert_text((200, 60), "Titolo a tutta pagina", fontsize=16, fontname="hebo")
    y = 110
    for left, right in zip(COL_LEFT, COL_RIGHT):
        page.insert_text((40, y), left, fontsize=11, fontname="helv")
        page.insert_text((310, y), right, fontsize=11, fontname="helv")
        y += 24
    if not scanned:
        doc.save(path)
        doc.close()
        return
    pix = page.get_pixmap(dpi=200)
    doc.close()
    image_doc = fitz.open()
    page = image_doc.new_page(width=595, height=842)
    page.insert_image(page.rect, stream=pix.tobytes("png"))
    image_doc.save(path, deflate=True, garbage=3)
    image_doc.close()


def _image_pdf(doc, path):
    pix = doc[0].get_pixmap(dpi=200)
    doc.close()
    image_doc = fitz.open()
    page = image_doc.new_page(width=595, height=842)
    page.insert_image(page.rect, stream=pix.tobytes("png"))
    image_doc.save(path, deflate=True, garbage=3)
    image_doc.close()


def draw_unequal(path: Path, scanned: bool) -> None:
    doc = fitz.open()
    page = doc.new_page(width=595, height=842)
    page.insert_text((150, 60), "Titolo colonne disuguali", fontsize=16, fontname="hebo")
    left = ["Capitolo U00060", "euro 5.000,00", "scadenza 2026"]
    right = [
        "La colonna destra descrive la spesa",
        "con importo complessivo 38.000,00 euro",
        "e riferimento PAP=00245-2026 resta",
    ]
    y = 110
    for l, r in zip(left, right):
        page.insert_text((40, y), l, fontsize=11, fontname="helv")
        page.insert_text((230, y), r, fontsize=11, fontname="helv")
        y += 24
    if scanned:
        _image_pdf(doc, path)
    else:
        doc.save(path); doc.close()


def draw_three_column(path: Path) -> None:
    doc = fitz.open()
    page = doc.new_page(width=595, height=842)
    cols = [
        ["Uno prima colonna qui", "Uno seconda colonna qui", "Uno terza colonna qui ok"],
        ["Due prima colonna qui", "Due seconda colonna qui", "Due terza colonna qui ok"],
        ["Tre prima colonna qui", "Tre seconda colonna qui", "Tre terza colonna qui ok"],
    ]
    for x, lines in zip((35, 215, 395), cols):
        y = 100
        for line in lines:
            page.insert_text((x, y), line, fontsize=9, fontname="helv")
            y += 24
    doc.save(path); doc.close()


def draw_mixed_pages(path: Path) -> None:
    doc = fitz.open()
    page = doc.new_page(width=595, height=842)
    page.insert_text((40, 100), "Pagina singola prima riga lunga qui", fontsize=12, fontname="helv")
    page.insert_text((40, 124), "Pagina singola seconda riga lunga qui", fontsize=12, fontname="helv")
    page2 = doc.new_page(width=595, height=842)
    y = 100
    for l, r in zip(COL_LEFT[:2], COL_RIGHT[:2]):
        page2.insert_text((40, y), l, fontsize=11, fontname="helv")
        page2.insert_text((310, y), r, fontsize=11, fontname="helv")
        y += 24
    page2.insert_text((170, y + 20), "Titolo intermedio sezione", fontsize=14, fontname="hebo")
    y += 70
    for l, r in zip(COL_LEFT[2:], COL_RIGHT[2:]):
        page2.insert_text((40, y), l, fontsize=11, fontname="helv")
        page2.insert_text((310, y), r, fontsize=11, fontname="helv")
        y += 24
    doc.save(path); doc.close()


def draw_rotated_scanned(path: Path) -> None:
    doc = fitz.open()
    page = doc.new_page(width=595, height=842)
    page.insert_text((72, 200), "Testo ruotato di prova atto amministrativo", fontsize=14, fontname="helv")
    pix = page.get_pixmap(dpi=200)
    doc.close()
    image_doc = fitz.open()
    page = image_doc.new_page(width=595, height=842)
    page.insert_image(page.rect, stream=pix.tobytes("png"), rotate=180)
    image_doc.save(path, deflate=True, garbage=3)
    image_doc.close()


def draw_watermark_scanned(path: Path) -> None:
    doc = fitz.open()
    page = doc.new_page(width=595, height=842)
    page.insert_text((72, 140), TITLE, fontsize=22, fontname="hebo")
    page.insert_text((72, 180), BODY[0], fontsize=12, fontname="helv")
    pix = page.get_pixmap(dpi=200)
    doc.close()
    image_doc = fitz.open()
    page = image_doc.new_page(width=595, height=842)
    page.insert_image(page.rect, stream=pix.tobytes("png"))
    page.insert_text((72, 40), "Documento di Consultazione", fontsize=12, fontname="helv")
    image_doc.save(path, deflate=True, garbage=3)
    image_doc.close()


if __name__ == "__main__":
    born = HERE / "born-digital.pdf"
    scanned = HERE / "scanned.pdf"
    draw_born_digital(born)
    draw_scanned(scanned)
    draw_two_column(HERE / "two-column-born-digital.pdf", scanned=False)
    draw_two_column(HERE / "two-column-scanned.pdf", scanned=True)
    draw_unequal(HERE / "two-column-unequal-scanned.pdf", scanned=True)
    draw_three_column(HERE / "three-column-born-digital.pdf")
    draw_mixed_pages(HERE / "mixed-pages-born-digital.pdf")
    draw_rotated_scanned(HERE / "rotated-scanned.pdf")
    draw_watermark_scanned(HERE / "watermark-scanned.pdf")
    for p in (born, scanned):
        with fitz.open(p) as d:
            chars = sum(len(pg.get_text().strip()) for pg in d)
        print(f"{p.name}: {p.stat().st_size} bytes, text-layer chars={chars}")
    sys.exit(0)
