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


if __name__ == "__main__":
    born = HERE / "born-digital.pdf"
    scanned = HERE / "scanned.pdf"
    draw_born_digital(born)
    draw_scanned(scanned)
    for p in (born, scanned):
        with fitz.open(p) as d:
            chars = sum(len(pg.get_text().strip()) for pg in d)
        print(f"{p.name}: {p.stat().st_size} bytes, text-layer chars={chars}")
    sys.exit(0)
