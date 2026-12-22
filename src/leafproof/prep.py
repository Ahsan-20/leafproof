"""Prepare a book: page images, OCR by three engines, and one numbered draft per page.

Writes into work/<book>/ (NNNN = File-Marker, the 1-based PDF page):

    pages/NNNN.png       the page image every OCR engine reads
    view/NNNN.png        the same page, smaller: what a reviewer looks at
    ocr/, regions/       Tesseract: whole page first, then region by region in reading order
    layout/, witness/    layout boxes and the second OCR (PP-OCRv6)
    vl/                  the page reader (PaddleOCR-VL)
    draft/NNNN.txt       the numbered draft: the reader's text, checked against both OCR engines
    cv.json              facts measured on the image: printed page number, tables, large print, duplicates
    manifest.json        page list, blank pages

Finished steps are skipped, so an interrupted run resumes.
"""
import json
import math
import os
import re
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import cv2
import numpy as np
import pypdfium2 as pdfium

from . import regions, runtime, vl_draft
from .draft import write_drafts
from .imaging import analyze, hamming, number_tokens, parse_tsv, read_png, save_png, tsv_to_text
from .workspace import book_dir, manifest, setting, source_pdf, tesseract_exe

LONG_EDGE = 2200          # px of a page image: small footnote and index print stays legible
MAX_TOKENS = 4700         # visual tokens of an image, ceil(w/28) * ceil(h/28): above this Claude scales it down
VIEW_EDGE = 1568          # px of the full-page view; pages with footnotes get LONG_EDGE
BLANK_INK = 0.003         # a page is blank with almost no dark pixels in a small render ...
BLANK_INK_SHARP = 0.01    # ... and in a larger one (a small render washes grey type out) ...
BLANK_TEXT_CHARS = 5      # ... and fewer characters than this in the PDF's text layer


def workers() -> int:
    return setting("prep", "workers", max(2, min(12, os.cpu_count() or 4)))


# ---------------------------------------------------------------- page images
def render(page, long_edge: int, max_tokens: int = 0) -> np.ndarray:
    """A PDF page as a grey image whose longer side is `long_edge` px (less when it would pass max_tokens)."""
    w, h = page.get_size()
    zoom = long_edge / max(w, h)
    while max_tokens and math.ceil(w * zoom / 28) * math.ceil(h * zoom / 28) > max_tokens:
        zoom *= 0.97
    img = page.render(scale=zoom, grayscale=True).to_numpy()
    return img[:, :, 0] if img.ndim == 3 else img


def is_blank(page) -> bool:
    """Judged on the image; the text layer only speaks for a page that looks empty."""
    if (render(page, 200) < 160).mean() >= BLANK_INK or (render(page, 1000) < 200).mean() >= BLANK_INK_SHARP:
        return False
    return len(page.get_textpage().get_text_range().strip()) < BLANK_TEXT_CHARS


def page_images(pdf: Path, out: Path, force: bool) -> tuple:
    """pages/NNNN.png for every page with content. -> (page count, File-Markers with content)"""
    doc, keep = pdfium.PdfDocument(pdf), []
    # PDFium runs on one thread; writing the PNG files is the slow half and runs beside it
    with ThreadPoolExecutor(max_workers=4) as ex:
        writes = []
        for fm in range(1, len(doc) + 1):
            page = doc[fm - 1]
            if not is_blank(page):
                keep.append(fm)
                png = out / f"{fm:04d}.png"
                if force or not png.exists():
                    writes.append(ex.submit(save_png, png, render(page, LONG_EDGE, MAX_TOKENS)))
            page.close()
            while len(writes) > 16:                       # a page image is ~4 MB in memory
                writes.pop(0).result()
        for w in writes:
            w.result()
    n = len(doc)
    doc.close()
    return n, keep


# ---------------------------------------------------------------- whole-page Tesseract + image facts
def _tesseract(source, *args) -> str:
    """Tesseract on a file (Path) or on PNG bytes."""
    name, data = (str(source), None) if isinstance(source, Path) else ("stdin", source)
    r = subprocess.run([tesseract_exe(), name, "stdout", *args], input=data, capture_output=True)
    return r.stdout.decode("utf-8", errors="replace")


def _strips(img, share: float) -> list:
    """The OCR text of the page's top and bottom strips: a lone page number is easily missed on the whole page."""
    h = img.shape[0]
    return [_tesseract(cv2.imencode(".png", part)[1].tobytes(), "--psm", "11")
            for part in (img[: int(h * share)], img[int(h * (1 - share)):])]


def _ocr_page(png: Path, ocr_dir: Path, force: bool) -> tuple:
    page_p, tsv_p = ocr_dir / f"{png.stem}.page.tsv", ocr_dir / f"{png.stem}.tsv"
    if page_p.exists() and not force:                      # region OCR ran before: start again from the whole page
        tsv_p.write_bytes(page_p.read_bytes())
    elif force or not tsv_p.exists():
        tsv_p.write_text(_tesseract(png, "--psm", "3", "tsv"), encoding="utf-8")
        page_p.unlink(missing_ok=True)
    tsv = tsv_p.read_text(encoding="utf-8")
    (ocr_dir / f"{png.stem}.txt").write_text(tsv_to_text(tsv), encoding="utf-8")
    strip_p = ocr_dir / f"{png.stem}.strips.txt"
    if force or not strip_p.exists():
        strip_p.write_text("\n".join(t.strip() for t in _strips(read_png(png), 0.09)),
                           encoding="utf-8")
    return int(png.stem), analyze(png, tsv, strip_p.read_text(encoding="utf-8"))


def fix_rotation(root: Path, fm: int) -> int:
    """A page scanned sideways (landscape table) reads as garbage. When Tesseract is unsure of its words, ask it for
    the orientation, turn the image and read it again; kept only when that is clearly better. -> degrees turned."""
    def confidence():
        words, _ = parse_tsv((root / "ocr" / f"{fm:04d}.tsv").read_text(encoding="utf-8"))
        c = [w["conf"] for w in words if w["conf"] >= 0]
        return len(words), sum(c) / len(c) if c else None

    n, conf = confidence()
    if n < 8 or (conf is not None and conf >= 70):
        return 0
    png = root / "pages" / f"{fm:04d}.png"
    osd = _tesseract(png, "--psm", "0")
    m, sure = re.search(r"Rotate: (\d+)", osd), re.search(r"Orientation confidence: ([\d.]+)", osd)
    if not m or int(m.group(1)) == 0 or (sure and float(sure.group(1)) < 2):
        return 0
    rot, img = int(m.group(1)), read_png(png)
    turn = {90: cv2.ROTATE_90_CLOCKWISE, 180: cv2.ROTATE_180, 270: cv2.ROTATE_90_COUNTERCLOCKWISE}[rot]
    save_png(png, cv2.rotate(img, turn))
    _ocr_page(png, root / "ocr", True)
    n2, conf2 = confidence()
    if (conf2 or 0) < (conf or 0) + 10 or n2 < n * 0.5:
        save_png(png, img)
        _ocr_page(png, root / "ocr", True)
        return 0
    return rot


def _save_cv(root: Path, cv: dict, duplicates: list) -> None:
    (root / "cv.json").write_text(json.dumps({"pages": cv, "duplicates": duplicates}, indent=1), encoding="utf-8")


def pages_and_ocr(slug: str, force: bool = False) -> None:
    """Step 1, on the CPU: page images, whole-page Tesseract, image facts, manifest."""
    pdf, root = source_pdf(slug), book_dir(slug)
    for sub in ("pages", "ocr"):
        (root / sub).mkdir(parents=True, exist_ok=True)
    n, pages = page_images(pdf, root / "pages", force)
    png = {fm: root / "pages" / f"{fm:04d}.png" for fm in pages}
    with ThreadPoolExecutor(max_workers=workers()) as ex:
        cv = dict(ex.map(lambda fm: _ocr_page(png[fm], root / "ocr", force), pages))
        rotated = {fm: rot for fm, rot in zip(pages, ex.map(lambda fm: fix_rotation(root, fm), pages)) if rot}
    for fm, rot in rotated.items():
        cv[fm] = dict(_ocr_page(png[fm], root / "ocr", False)[1], rotated=rot)
    duplicates = [[a, b] for i, a in enumerate(pages) for b in pages[i + 1:]
                  if cv[a]["words"] > 20 and hamming(cv[a]["dhash"], cv[b]["dhash"]) <= 2]
    _save_cv(root, cv, duplicates)
    (root / "manifest.json").write_text(json.dumps(
        {"pdf": pdf.name, "page_count": n, "blank_pages": sorted(set(range(1, n + 1)) - set(pages)), "pages": pages,
         "prep_incomplete": True}, indent=2), encoding="utf-8")
    print(f"  {n} PDF pages, {len(pages)} with content" + (f", turned upright: {sorted(rotated)}" if rotated else ""),
          flush=True)


# ---------------------------------------------------------------- drafts + views
def make_views(slug: str) -> None:
    """view/NNNN.png: the page as a reviewer sees it, never turned. Its top and bottom strips give more candidates for the printed page number (cv.json)."""
    root, m = book_dir(slug), manifest(slug)
    (root / "view").mkdir(exist_ok=True)
    doc = pdfium.PdfDocument(source_pdf(slug))
    for fm in m["pages"]:
        dst = root / "view" / f"{fm:04d}.png"
        if dst.exists():
            continue
        boxes = json.loads((root / "layout" / f"{fm:04d}.json").read_text(encoding="utf-8"))["boxes"]
        edge = LONG_EDGE if any(b["label"] == "footnote" for b in boxes) else VIEW_EDGE
        save_png(dst, render(doc[fm - 1], edge))
    doc.close()

    def candidates(fm):
        return number_tokens(" ".join(_strips(read_png(root / "view" / f"{fm:04d}.png"), 0.10)))

    data = json.loads((root / "cv.json").read_text(encoding="utf-8"))
    with ThreadPoolExecutor(max_workers=workers()) as ex:
        for fm, found in zip(m["pages"], ex.map(candidates, m["pages"])):
            c = data["pages"][str(fm)]
            c["page_candidates"] = sorted(set(found) | set(c.get("page_candidates", [])))
    _save_cv(root, data["pages"], data["duplicates"])


def drafts(slug: str) -> None:
    """Last step, on the CPU: region OCR, the checked draft of every page, the reviewer's views."""
    pages = manifest(slug)["pages"]
    regions.run(slug, pages, workers())
    records = vl_draft.run(slug, pages)
    write_drafts(slug)
    make_views(slug)
    m = manifest(slug)
    m.pop("prep_incomplete", None)
    (book_dir(slug) / "manifest.json").write_text(json.dumps(m, indent=2), encoding="utf-8")
    back = [r["fm"] for r in records if r["fallback"]]
    print(f"  {len(records)} drafts" + (f"; pages the reader could not handle (OCR draft): {back}" if back else ""),
          flush=True)


def prep(slugs: list, force: bool = False) -> None:
    """All steps for some books. The GPU steps run one after the other over all books, so each model loads once."""
    for s in slugs:
        if any((book_dir(s) / "ann").glob("*.txt")):
            # an annotation names the line numbers of its draft: a new draft would make every one of them wrong
            raise SystemExit(f"{s}: has annotations already; preparing it again would invalidate them "
                             f"(remove work/{s}/ann to start over)")
    runtime.require_images()
    others = runtime.other_gpu_programs()
    if others:
        print(f"note: other programs use the GPU ({', '.join(others)}); close them if the reader hangs", flush=True)
    for s in slugs:
        print(f"{s}: page images and Tesseract", flush=True)
        if force:
            for sub in ("layout", "witness", "vl", "view", "view_s"):
                for f in (book_dir(s) / sub).glob("*"):
                    f.unlink()
        pages_and_ocr(s, force)
    for s in slugs:
        print(f"{s}: layout", flush=True)
        runtime.detect(s)
    if any(not (book_dir(s) / "vl" / f"{p:04d}.json").exists() for s in slugs for p in manifest(s)["pages"]):
        with runtime.server():
            for s in slugs:
                print(f"{s}: page reader", flush=True)
                runtime.read(s)
    for s in slugs:
        print(f"{s}: drafts", flush=True)
        drafts(s)
        print(f"{s}: ready. Next: `leafproof describe {s}`", flush=True)
