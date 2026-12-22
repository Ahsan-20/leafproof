"""Layout-aware OCR: layout boxes -> reading order -> Tesseract per region.

Whole-page Tesseract reads photo grids column by column and merges side-by-side columns into one line. Instead:
  1. take the layout detector's boxes (work/<slug>/layout/NNNN.json); drop running heads, page numbers, edge tabs
  2. order them with an XY-cut that cuts horizontally only at real gaps: photo grids read row by row, text columns
     column by column
  3. OCR each text region on its own crop; photos are never OCR'd (labelled drawings: see diagram_labels)
  4. move step numerals to the start of their region ("installa- 9 tions" -> "9 ... installations")
  5. bring back confident whole-page words that no region produced
Output: ocr/NNNN.tsv + .txt in Tesseract's TSV format (one block per region, in reading order), so drafts and
annotations work unchanged; regions/NNNN.json keeps each block's label.
"""
import io
import json
import re
import subprocess
from concurrent.futures import ThreadPoolExecutor

from PIL import Image, ImageDraw, ImageOps

from .imaging import parse_tsv, tsv_to_text
from .workspace import book_dir, manifest, tesseract_exe

HEADER = "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext"
EDGE_LABELS = {"header", "footer", "number", "header_image", "footer_image"}
PICTURE_LABELS = {"image", "chart", "seal", "header_image", "footer_image"}
PAD = 12


def tesseract(img: Image.Image, psm: int, extra=()) -> str:
    buf = io.BytesIO()
    img.save(buf, "PNG")
    r = subprocess.run([tesseract_exe(), "stdin", "stdout", "--psm", str(psm), *extra, "tsv"],
                       input=buf.getvalue(), capture_output=True)
    return r.stdout.decode("utf-8", "replace")


def area(b):
    return max(0, b[2] - b[0]) * max(0, b[3] - b[1])


def overlap(a, b):
    return area([max(a[0], b[0]), max(a[1], b[1]), min(a[2], b[2]), min(a[3], b[3])])


# ---------------------------------------------------------------- 1-2 select
def select(boxes, W, H):
    """-> text units (to OCR, in order), pictures (cut obstacles, never OCR'd), small badge boxes."""
    units, pics, badges = [], [], []
    for b in boxes:
        x0, y0, x1, y1 = b["bbox"]
        lab = b["label"]
        cy = (y0 + y1) / 2
        if lab in EDGE_LABELS and (cy < 0.12 * H or cy > 0.88 * H):
            continue                                   # running head/foot, page number
        if lab == "aside_text" and (x1 - x0) < 0.08 * W and (x0 > 0.88 * W or x1 < 0.12 * W):
            continue                                   # chapter tab on the page edge
        if lab in PICTURE_LABELS:
            if (x1 - x0) < 0.07 * W and (y1 - y0) < 0.08 * H:
                badges.append(b)                       # step badge / big numeral
            else:
                pics.append(b)
            continue
        units.append(dict(b))
    return units, pics, badges


# ---------------------------------------------------------------- 3 order
def _gaps(units, axis):
    """Merged projection intervals on one axis -> list of (gap_start, gap_end)."""
    i0, i1 = (1, 3) if axis == "y" else (0, 2)
    iv = sorted((u["bbox"][i0], u["bbox"][i1]) for u in units)
    merged = [list(iv[0])]
    for a, b in iv[1:]:
        if a <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a, b])
    return [(merged[k][1], merged[k + 1][0]) for k in range(len(merged) - 1)]


def _split(units, axis, cuts):
    i0 = 1 if axis == "y" else 0
    groups = [[] for _ in range(len(cuts) + 1)]
    for u in units:
        k = sum(1 for c in cuts if u["bbox"][i0] >= c)
        groups[k].append(u)
    return [g for g in groups if g]


def xycut(units, lh, pics=(), prefer="y"):
    """Recursive XY-cut over the TEXT units only (a full-width photo must not block the column cut).
    Horizontal cuts need a real gap: >= 2.5 line heights, or >= 1 line height when a
    picture fills the gap (a photo row between caption rows). Vertical cuts (gutters) need >= 0.6 lh."""
    if len(units) <= 1:
        return units
    for axis in ((prefer, "x" if prefer == "y" else "y")):
        cuts = []
        for g0, g1 in _gaps(units, axis):
            size = g1 - g0
            if axis == "x":
                ok = size >= 0.6 * lh
            else:
                pic_in_gap = any(min(p["bbox"][3], g1) - max(p["bbox"][1], g0) > 0.5 * size for p in pics)
                ok = size >= 2.5 * lh or (pic_in_gap and size >= lh)
            if ok:
                cuts.append((g0 + g1) / 2)
        if cuts:
            out = []
            for g in _split(units, axis, cuts):
                out += xycut(g, lh, pics, "x" if axis == "y" else "y")
            return out
    return sorted(units, key=lambda u: (u["bbox"][1], u["bbox"][0]))


def is_drawing(img, b):
    """Drawing (diagram with labels, often shaded: 50-60% white) vs photo (~0-20% white)."""
    x0, y0, x1, y1 = [int(v) for v in b["bbox"]]
    hist = img.crop((x0, y0, x1, y1)).reduce(4).histogram()
    return sum(hist) > 0 and sum(hist[216:]) > 0.35 * sum(hist)


LABEL_LINE_RE = re.compile(r"[A-Z][a-z]+(?:[ -][a-z()]+){0,3}|[a-z]+(?: [a-z]+){0,2}")


def witness_labels(slug, fm, b, strict=True):
    """Labels of a shaded drawing that is_drawing() takes for a photo (e.g. grey valve diagrams, whose labels
    would all be missing from the draft). The witness OCR reads them cleanly; a picture counts as a labelled
    drawing when >= 5 confident short lines sit inside it and most are label-like ("Valve head",
    "Rocker arm shaft", "margin"). Photos with text in them ("CONCRETE MIX", "INSPECTION RECORD",
    "City of Springfield") fail that test. strict=False (a drawing by is_drawing): every confident witness line
    inside it, because Tesseract psm 11 reads white line art as junk ("WE Ly Zr").
    Returns word dicts, or None when the page has no witness OCR (CPU prep)."""
    p = book_dir(slug) / "witness" / f"{fm:04d}.json"
    if not p.exists():
        return None
    x0, y0, x1, y1 = b["bbox"]
    lines = [ln for ln in json.loads(p.read_text(encoding="utf-8"))["lines"]
             if ln["score"] >= 0.95 and len(ln["text"].split()) <= (4 if strict else 12)
             and re.search(r"[A-Za-z]{2}", ln["text"])
             and x0 <= (ln["box"][0] + ln["box"][2]) / 2 <= x1 and y0 <= (ln["box"][1] + ln["box"][3]) / 2 <= y1]
    labels = [ln for ln in lines if LABEL_LINE_RE.fullmatch(ln["text"].strip())]
    if strict and (len(labels) < 5 or len(labels) < 0.6 * len(lines)):
        return []
    lines.sort(key=lambda ln: (ln["box"][1], ln["box"][0]))
    words = []                     # one entry per word (the safety net counts words), x spread by characters
    for i, ln in enumerate(lines, 1):
        bx0, by0, bx1, by1 = ln["box"]
        text = ln["text"].strip()
        per = (bx1 - bx0) / max(1, len(text))
        pos = 0
        for tok in text.split():
            at = text.index(tok, pos)
            pos = at + len(tok)
            words.append({"text": tok, "conf": round(100 * ln["score"], 1), "x": int(bx0 + at * per),
                          "y": int(by0), "w": max(1, int(len(tok) * per)), "h": int(by1 - by0), "par": 1, "line": i})
    return words


def figure_words(img, b):
    """Labels printed inside a drawing (sparse text, psm 11); confident, word-like tokens only."""
    x0, y0, x1, y1 = [int(v) for v in b["bbox"]]
    words, _ = parse_tsv(tesseract(img.crop((x0, y0, x1, y1)), 11))
    keep = [w for w in words if w["conf"] >= 60 and re.search(r"[A-Za-z0-9]{2,}", w["text"])]
    for w in keep:
        w["x"] += x0
        w["y"] += y0
    return keep


# ---------------------------------------------------------------- 4-5 OCR
def ocr_region(img, u, masks, body_h):
    """Tesseract on one region crop; words back in page coordinates. Badge boxes inside are whited out."""
    x0, y0, x1, y1 = [int(v) for v in u["bbox"]]
    X0, Y0 = max(0, x0 - PAD), max(0, y0 - PAD)
    crop = img.crop((X0, Y0, min(img.width, x1 + PAD), min(img.height, y1 + PAD))).copy()
    d = ImageDraw.Draw(crop)
    for m in masks:
        mx0, my0, mx1, my1 = m["bbox"]
        d.rectangle([mx0 - X0 - 2, my0 - Y0 - 2, mx1 - X0 + 2, my1 - Y0 + 2], fill=255)
    psm = 7 if (y1 - y0) < 1.8 * body_h and u["label"] != "table" else 6   # psm 4 lost table header rows
    words, _ = parse_tsv(tesseract(crop, psm))
    for w in words:
        w["x"] += X0
        w["y"] += Y0
    return words


def badge_digit(img, b):
    """Read a step badge (white digit on a dark square, or a big plain numeral)."""
    x0, y0, x1, y1 = [int(v) for v in b["bbox"]]
    crop = img.crop((x0, y0, x1, y1))
    if sum(crop.getdata()) / max(1, crop.width * crop.height) < 110:
        crop = ImageOps.invert(crop)
    crop = ImageOps.expand(crop, border=20, fill=255)
    words, _ = parse_tsv(tesseract(crop, 8, ["-c", "tessedit_char_whitelist=0123456789"]))
    m = re.search(r"\d{1,2}", " ".join(w["text"] for w in words if w["conf"] > 30))
    return m.group(0) if m else None


def lift_numerals(words, body_h):
    """A lone 1-2 digit token much taller than the body text is a step numeral: move it to the front."""
    big = [w for w in words if re.fullmatch(r"\d{1,2}", w["text"]) and w["h"] > 1.6 * body_h]
    if len(big) != 1:
        return words
    n = big[0]
    rest = [w for w in words if w is not n]
    if not rest:
        return words
    first = min(rest, key=lambda w: (w["block"], w["par"], w["line"], w["x"]))
    n.update(block=first["block"], par=first["par"], line=first["line"], x=first["x"] - 1)
    return [n] + rest


# ---------------------------------------------------------------- page
def diagram_labels(slug):
    """meta.yaml diagram_labels: keep (default: printed labels in drawings carry facts for RAG) | skip."""
    import yaml
    p = book_dir(slug) / "meta.yaml"
    meta = (yaml.safe_load(p.read_text(encoding="utf-8")) or {}) if p.exists() else {}
    return meta.get("diagram_labels", "keep")


def page_body_h(words):
    hs = sorted(w["h"] for w in words if w["text"].isalpha() and w["text"].islower() and len(w["text"]) > 2)
    return hs[len(hs) // 2] if hs else 20


def page_ocr_path(slug, fm):
    """Whole-page Tesseract of prep (kept as NNNN.page.tsv once region OCR replaces NNNN.tsv)."""
    o = book_dir(slug) / "ocr"
    for name in (f"{fm:04d}.page.tsv", f"{fm:04d}.tsv"):
        if (o / name).exists():
            return o / name
    return None


def inside(w, b):
    cx, cy = w["x"] + w["w"] / 2, w["y"] + w["h"] / 2
    return b[0] <= cx <= b[2] and b[1] <= cy <= b[3]


def run_page(slug, fm):
    d = book_dir(slug)
    img = Image.open(d / "pages" / f"{fm:04d}.png").convert("L")
    W, H = img.size
    boxes = json.loads((d / "layout" / f"{fm:04d}.json").read_text(encoding="utf-8"))["boxes"]
    po = page_ocr_path(slug, fm)
    page_words, _ = parse_tsv(po.read_text(encoding="utf-8")) if po else ([], [])
    lh = page_body_h(page_words)
    units, pics, badges = select(boxes, W, H)
    # drop units inside another unit (nested duplicates)
    units = [u for u in units if not any(v is not u and area(v["bbox"]) > area(u["bbox"])
                                         and overlap(u["bbox"], v["bbox"]) > 0.8 * area(u["bbox"]) for v in units)]
    # labels inside drawings (meta diagram_labels: keep, the default) become their own region; photos never
    drawings = []
    if diagram_labels(slug) == "keep":
        for p in pics:
            need = 1                       # one clean witness label is enough
            if is_drawing(img, p):         # witness OCR when the prep ran on GPU, else Tesseract
                fw = witness_labels(slug, fm, p, strict=False)
                if fw is None:
                    fw, need = figure_words(img, p), 3
            else:                          # shaded drawing that looks like a photo: only clear label lines
                fw = witness_labels(slug, fm, p) or []
            if len(fw) >= need:
                drawings.append(p["bbox"])
                units.append({"label": "figure_text", "score": p["score"], "bbox": p["bbox"], "_words": fw})
    # 4-5: OCR every region on its own crop; step numerals and badges go to the front of their region
    for u in units:
        masks = [b for b in badges if overlap(b["bbox"], u["bbox"]) > 0.3 * area(b["bbox"])]
        words = [dict(w, block=1) for w in u["_words"]] if "_words" in u else ocr_region(img, u, masks, lh)
        words = lift_numerals(words, lh)
        near = [b for b in badges if b not in masks and 0 <= u["bbox"][0] - b["bbox"][2] < 40
                and overlap([0, b["bbox"][1], W, b["bbox"][3]], [0, u["bbox"][1], W, u["bbox"][3]]) > 0]
        digit = None
        for b in masks + near:
            digit = digit or badge_digit(img, b)
        if digit and words and not re.fullmatch(r"\d{1,2}", words[0]["text"]):
            words = [dict(words[0], text=digit, conf=50.0, x=words[0]["x"] - 1)] + words
        u["_ocr"] = words
    # 6: safety net. A confident whole-page word that no region produced (layout miss, crop misread)
    # comes back on its own line at its place; never from dropped heads/feet or from photos.
    from rapidfuzz import fuzz
    norm = lambda t: re.sub(r"\W", "", t.lower())                       # noqa: E731
    have = {}
    for u in units:
        for w in u["_ocr"]:
            have[norm(w["text"])] = have.get(norm(w["text"]), 0) + 1
    joined = norm("".join(w["text"] for u in units for w in u["_ocr"]))  # catches "anda" = "and a"
    kept_b = [u["bbox"] for u in units]
    banned = [b["bbox"] for b in boxes if b["label"] in EDGE_LABELS | {"aside_text"} and not any(
        overlap(b["bbox"], k) > 0.5 * area(b["bbox"]) for k in kept_b)]
    banned += [p["bbox"] for p in pics if p["bbox"] not in drawings]
    lost = {}
    for w in page_words:
        key = norm(w["text"])
        if w["conf"] < 75 or len(key) < 2 or any(inside(w, b) for b in banned):
            continue
        if have.get(key, 0) > 0:
            have[key] -= 1
            continue
        near = next((k for k, c in have.items() if c > 0 and len(key) >= 3 and fuzz.ratio(key, k) >= 80), None)
        if near:                                       # the region read it slightly differently: same word
            have[near] -= 1
            continue
        if key not in have and len(key) >= 3 and key in joined:
            continue                                   # never read by a region as a word: a split ("anda")
        lost.setdefault((w["block"], w["par"], w["line"]), []).append(dict(w))
    lost = {k: ws for k, ws in lost.items() if len(ws) >= 2 or len(norm(ws[0]["text"])) >= 4}
    for ws in lost.values():
        ws.sort(key=lambda w: w["x"])
        for w in ws:
            w.update(block=1, par=1, line=1)
        units.append({"label": "recovered", "score": 0, "_ocr": ws,
                      "bbox": [min(w["x"] for w in ws), min(w["y"] for w in ws),
                               max(w["x"] + w["w"] for w in ws), max(w["y"] + w["h"] for w in ws)]})
    # Layout missed much of the page (light index columns: over 15% of the words only "recovered"):
    # whole-page Tesseract reads plain columns well, so use that page as it is.
    n_all = sum(len(u["_ocr"]) for u in units)
    n_rec = sum(len(u["_ocr"]) for u in units if u["label"] == "recovered")
    if po and n_all >= 40 and n_rec > 0.15 * n_all:
        return po.read_text(encoding="utf-8"), [{"block": 0, "label": "whole_page_fallback", "bbox": [0, 0, W, H]}]
    # 3: reading order
    ordered = xycut(units, lh, pics)
    rows, regions = [HEADER], []
    for bi, u in enumerate(ordered, 1):
        words = u["_ocr"]
        if not any(re.search(r"[A-Za-z0-9]{2}", w["text"]) for w in words):
            continue                                   # only marks ("|", ":", "g", "i": a dotted divider, page-edge noise)
        regions.append({"block": bi, "label": u["label"], "bbox": [int(v) for v in u["bbox"]]})
        for k, w in enumerate(words, 1):
            rows.append(f"5\t1\t{bi}\t{w['par']}\t{w['line']}\t{k}\t{w['x']}\t{w['y']}\t{w['w']}\t{w['h']}\t"
                        f"{w['conf']}\t{w['text']}")
    return "\n".join(rows) + "\n", regions


def run(slug, pages=None, workers=8):
    """Region OCR for the given pages: ocr/NNNN.tsv + .txt and regions/NNNN.json. The whole-page OCR of the prep
    is kept as ocr/NNNN.page.tsv (safety net and second reading)."""
    d = book_dir(slug)
    pages = [p for p in pages or manifest(slug)["pages"] if (d / "layout" / f"{p:04d}.json").exists()]
    (d / "regions").mkdir(exist_ok=True)

    def one(fm):
        tsv, regions = run_page(slug, fm)
        page = d / "ocr" / f"{fm:04d}.page.tsv"
        if not page.exists():
            page.write_bytes(page_ocr_path(slug, fm).read_bytes())
        (d / "ocr" / f"{fm:04d}.tsv").write_text(tsv, encoding="utf-8")
        (d / "ocr" / f"{fm:04d}.txt").write_text(tsv_to_text(tsv), encoding="utf-8")
        (d / "regions" / f"{fm:04d}.json").write_text(json.dumps(regions), encoding="utf-8")
        return fm

    with ThreadPoolExecutor(workers) as ex:
        return list(ex.map(one, pages))
