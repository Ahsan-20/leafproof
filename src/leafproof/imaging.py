"""Computer-vision helpers for page prep and verification (OpenCV + Tesseract TSV geometry).

Nothing here produces book text. It produces *facts about the page* that let code check the reviewer:
  page_candidates numbers seen in the top/bottom strips (book-wide vote -> witness for @@PAGE)
  heading_lines lines printed much larger than body text (witness for missed headings)
  small_bottom  small-print lines at the page bottom (witness for missed footnotes)
  table_grid    ruled table detected (horizontal + vertical rules)
  ruled_lines   many long horizontal rules (writing-lines "Notes" page)
  figure_area   share of the page covered by non-text ink blobs (photo/chart/diagram)
  dhash         64-bit difference hash (duplicate scanned pages)
"""
import re
from pathlib import Path

import cv2
import numpy as np

ROMAN_RE = re.compile(r"^[ivxlcdm]{1,7}$", re.I)


# ---------------------------------------------------------------- files
def save_png(path: Path, img: np.ndarray) -> None:
    """cv2.imwrite cannot handle non-ASCII paths on Windows; written in one step, so a file is always complete."""
    tmp = path.with_suffix(".tmp")
    tmp.write_bytes(cv2.imencode(".png", img)[1].tobytes())
    tmp.replace(path)


def read_png(path: Path) -> np.ndarray:
    return cv2.imdecode(np.frombuffer(path.read_bytes(), np.uint8), cv2.IMREAD_GRAYSCALE)


# ---------------------------------------------------------------- tesseract tsv
def parse_tsv(tsv: str):
    """Words with boxes from `tesseract img - tsv`; returns list of dicts and grouped lines."""
    words = []
    for row in tsv.splitlines()[1:]:
        f = row.split("\t")
        if len(f) < 12 or f[0] != "5" or not f[11].strip():
            continue
        try:
            conf = float(f[10])
        except ValueError:
            conf = -1
        words.append({"block": int(f[2]), "par": int(f[3]), "line": int(f[4]),
                      "x": int(f[6]), "y": int(f[7]), "w": int(f[8]), "h": int(f[9]),
                      "conf": conf, "text": f[11].strip()})
    lines = {}
    for wd in words:
        lines.setdefault((wd["block"], wd["par"], wd["line"]), []).append(wd)
    out = []
    for ws in lines.values():
        ws.sort(key=lambda d: d["x"])
        hs = sorted(d["h"] for d in ws if d["text"].isalpha() or len(d["text"]) > 2) or [ws[0]["h"]]
        out.append({"text": " ".join(d["text"] for d in ws), "y": min(d["y"] for d in ws),
                    "block": ws[0]["block"], "par": ws[0]["par"], "x": min(d["x"] for d in ws),
                    "x1": max(d["x"] + d["w"] for d in ws),
                    "y1": max(d["y"] + d["h"] for d in ws), "h": hs[len(hs) // 2], "n": len(ws)})
    # keep Tesseract's own order: it is the reading order (columns read correctly)
    return words, out


def tsv_to_text(tsv: str) -> str:
    _, lines = parse_tsv(tsv)
    return "\n".join(l["text"] for l in lines)


# ---------------------------------------------------------------- analysis
def dhash(gray: np.ndarray) -> str:
    small = cv2.resize(gray, (9, 8), interpolation=cv2.INTER_AREA)
    bits = (small[:, 1:] > small[:, :-1]).flatten()
    return f"{int(''.join('1' if b else '0' for b in bits), 2):016x}"


def rules(ink: np.ndarray):
    """Count long horizontal and vertical rules (morphological opening)."""
    h, w = ink.shape
    ink = cv2.morphologyEx(ink, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_RECT, (25, 1)))  # join dashes
    hk = cv2.getStructuringElement(cv2.MORPH_RECT, (max(20, w // 4), 1))
    vk = cv2.getStructuringElement(cv2.MORPH_RECT, (1, max(20, h // 12)))
    hl = cv2.morphologyEx(ink, cv2.MORPH_OPEN, hk)
    vl = cv2.morphologyEx(ink, cv2.MORPH_OPEN, vk)
    nh = cv2.connectedComponents(hl)[0] - 1
    nv = cv2.connectedComponents(vl)[0] - 1
    cross = int(np.count_nonzero(cv2.bitwise_and(cv2.dilate(hl, np.ones((5, 5), np.uint8)),
                                                 cv2.dilate(vl, np.ones((5, 5), np.uint8)))))
    return nh, nv, cross


def number_tokens(text: str) -> list:
    """Every standalone number (<= 4 digits) or lowercase roman numeral in a header/footer strip."""
    out = []
    for tok in re.split(r"[\s|]+", text):
        tok = tok.strip(".,:;-—–()[]|'\"")
        if (tok.isdigit() and len(tok) <= 4) or (ROMAN_RE.match(tok) and tok.lower() == tok):
            out.append(tok.lower())
    return out


def analyze(png_path, tsv: str, strip_text: str = "") -> dict:
    gray = read_png(png_path)
    h, w = gray.shape
    ink = (gray < 170).astype(np.uint8) * 255
    dark = ink.mean() > 0.4 * 255
    words, lines = parse_tsv(tsv)
    good = [l for l in lines if l["n"] >= 3]
    body_h = float(np.median([l["h"] for l in good])) if good else 0.0

    # printed page-number candidates (strip OCR + short edge lines). A single page is noisy
    # (list numbers near the edge), so verify_pages.py votes across the whole book.
    cands = number_tokens(strip_text)
    for l in lines:
        cy = (l["y"] + l["y1"]) / 2 / h
        if (cy < 0.09 or cy > 0.91) and l["n"] <= 4 and ".." not in l["text"]:
            cands += number_tokens(l["text"])
    page_candidates = sorted(set(cands))

    heading_lines = []
    for i, l in enumerate(lines):
        if not body_h or not (0.06 < l["y"] / h < 0.94) or sum(c.isalpha() for c in l["text"]) < 3:
            continue
        gap = l["y"] - lines[i - 1]["y1"] if i else l["y"]
        letters = [c for c in l["text"] if c.isalpha()]
        caps = sum(c.isupper() for c in letters) / len(letters) > 0.85
        if l["h"] >= 1.45 * body_h or (l["h"] >= 1.1 * body_h and caps and l["n"] <= 8
                                       and gap >= 1.2 * body_h):
            heading_lines.append(l["text"])
    small_bottom = [l["text"] for l in lines
                    if body_h and l["y"] / h > 0.6 and l["h"] <= 0.8 * body_h and l["n"] >= 4
                    and l["y1"] / h < 0.94]

    nh, nv, cross = rules(ink) if not dark else (0, 0, 0)
    # figure area: ink blobs not covered by OCR word boxes
    mask = ink.copy()
    for wd in words:
        if wd["conf"] > 30:
            cv2.rectangle(mask, (wd["x"] - 3, wd["y"] - 3), (wd["x"] + wd["w"] + 3, wd["y"] + wd["h"] + 3), 0, -1)
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((15, 15), np.uint8))
    n, _, stats, _ = cv2.connectedComponentsWithStats(mask)
    # a figure is a big blob that is also dense; frames and rules are big but almost empty
    figs = [i for i in range(1, n) if stats[i][2] * stats[i][3] > 0.02 * w * h
            and stats[i][4] > 0.002 * w * h and stats[i][4] > 0.08 * stats[i][2] * stats[i][3]]
    big = len(figs)
    boxes = sum(stats[i][2] * stats[i][3] for i in figs)
    return {
        "height": h,
        "page_candidates": page_candidates,
        "body_text_h": round(body_h, 1),
        "heading_lines": heading_lines[:6],
        "small_bottom": small_bottom[:6],
        "table_grid": bool(nh >= 3 and nv >= 3 and cross > 0),   # a box frame alone has 2 verticals
        "h_rules": nh, "v_rules": nv,
        "ruled_lines": bool(nh >= 8 and len(words) < 60),
        "figure_area": 1.0 if dark else (round(boxes / (w * h), 3) if big else 0.0),
        "words": len(words),
        "dhash": dhash(gray),
    }


def hamming(a: str, b: str) -> int:
    return bin(int(a, 16) ^ int(b, 16)).count("1")
