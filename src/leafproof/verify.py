"""Cross-check each page's Markdown against an independent "witness" reading of the same page: Tesseract
(work/<slug>/ocr/) when present, else the PDF's own text layer.

A text layer can be poor, but its words are mostly right. A page where many witness words are missing from
the Markdown points to a skipped line or paragraph; a page with far more words than the witness has points to
invented or duplicated text. Flagged pages get re-read (by a second reviewer or by eye) before assembly.

verify() writes work/<slug>/verify.json and returns the flagged pages (`leafproof check`).
"""
import json
import re
from collections import Counter

from rapidfuzz import fuzz, process

from .imaging import parse_tsv
from .workspace import book_dir, manifest, page_height, witness_text

WORD_RE = re.compile(r"[a-z]{3,}")


def words(text: str):
    text = text.lower().replace("€", "e").replace("’", "'")
    text = re.sub(r"\[\^[^\]]+\]", " ", text)   # footnote refs
    text = re.sub(r"[#*_>|`]", " ", text)
    return WORD_RE.findall(text)


def coverage(src: list, tgt: list) -> float:
    """Share of src words that also appear in tgt (fuzzy, to forgive OCR noise)."""
    if not src:
        return 1.0
    tset = set(tgt)
    tlist = list(tset)
    hit = 0
    for w in src:
        if w in tset:
            hit += 1
        elif len(w) >= 5 and tlist and process.extractOne(w, tlist, scorer=fuzz.ratio,
                                                          score_cutoff=80):
            hit += 1
    return hit / len(src)


def page_offsets(cv: dict) -> Counter:
    """Book-wide vote: offset = File-Marker - printed number, over every numeric strip candidate."""
    votes = Counter()
    for fm, c in cv.items():
        for n in c.get("page_candidates", []):
            if n.isdigit():
                votes[int(fm) - int(n)] += 1
    return votes


def cv_checks(fm: int, raw_md: str, c: dict, offsets: list, header_lines: set,
              skip_texts: set = frozenset(), layout: set = None) -> list:
    """Compare what CV and Tesseract saw on the page with what the reviewer wrote. layout: the page's layout
    labels; when given, "table missing" needs a real table box and "figure not described" a chart box, so
    photo edges do not count."""
    why = []
    is_toc = "@@TOC" in raw_md
    m = re.match(r"@@PAGE\s+(\S+)", raw_md)
    tag = m.group(1).lower() if m else "?"
    cands = set(c.get("page_candidates", []))
    expect = [str(fm - o) for o in offsets if str(fm - o) in cands]
    if expect and tag != expect[0] and tag not in cands:
        why.append(f"@@PAGE {tag} but page shows {expect[0]} (book-wide offset vote)")
    body = raw_md.lower()
    heads = [ln.lstrip("#* ").lower() for ln in raw_md.splitlines()
             if ln.startswith("#") or ln.startswith("**") or "| " in ln]
    for hl in ([] if is_toc else c.get("heading_lines", [])):
        k = norm_line(hl)
        letters = [ch for ch in hl if ch.isalpha()]
        caps = letters and sum(ch.isupper() for ch in letters) / len(letters) > 0.85
        if len(k) < 4 or k in header_lines or k in skip_texts or not caps or len(k.split()) < 2:
            continue
        if not any(fuzz.partial_ratio(k, norm_line(h)) >= 85 for h in heads):
            why.append(f"large-print line '{hl[:40]}' is not a heading/bold line")
    small = "footnote" in layout if layout is not None else len(c.get("small_bottom", [])) >= 2
    if small and "[^" not in body and "@@empty" not in body:
        why.append("small print at page bottom but no footnotes written")
    table_seen = "table" in layout if layout is not None else c.get("table_grid")
    if table_seen and "|---" not in raw_md.replace(" ", "") and "@@toc" not in body:
        why.append("ruled table detected but no Markdown table written")
    chart_seen = "chart" in layout if layout is not None else 0.15 < c.get("figure_area", 0) < 0.95
    if chart_seen and not re.search(r"> \*\*(chart|diagram|photo|image)", body):
        why.append(f"figure covers {c.get('figure_area', 0):.0%} of page but no chart/diagram/photo written")
    return why


def ann_excluded(slug: str, fm: int):
    """(line numbers, normalized texts) that the page annotation dropped (D), rebuilt as a
    table (T) or replaced (R): their witness words are expected to be absent or changed."""
    ann_p = book_dir(slug) / "ann" / f"{fm:04d}.txt"
    if not ann_p.exists():
        return set(), set()
    from .annotations import parse_ann
    from .draft import ocr_lines
    a = parse_ann(ann_p.read_text(encoding="utf-8"))
    nums = set(a["drop"]) | {n for ns, _ in a["tables"] for n in ns} | set(a["repl"])
    texts = {norm_line(l["text"]) for l in ocr_lines(slug, fm) if l["n"] in nums}
    return nums, texts


def dropped_body_lines(slug: str, fm: int) -> list:
    """Lines the annotation dropped (D) although they sit in the body of the page (not in the
    top/bottom header/footer band) and hold real words: the cross-check found printed names,
    form labels and ad text dropped this way."""
    ann_p = book_dir(slug) / "ann" / f"{fm:04d}.txt"
    if not ann_p.exists():
        return []
    from .annotations import parse_ann
    from .draft import ocr_lines
    a = parse_ann(ann_p.read_text(encoding="utf-8"))
    lines = ocr_lines(slug, fm)
    if not lines or "y" not in lines[0]:
        return []                                   # lines without a position
    img_h = page_height(slug, fm)
    from .vocabulary import english_word
    tsv_p = book_dir(slug) / "ocr" / f"{fm:04d}.tsv"
    tsv_words = parse_tsv(tsv_p.read_text(encoding="utf-8"))[0] if tsv_p.exists() else []
    md_p = book_dir(slug) / "md" / f"{fm:04d}.md"
    md_words = set(re.findall(r"[a-z]+", md_p.read_text(encoding="utf-8").lower())) if md_p.exists() else set()
    out = []
    for l in lines:
        if l["n"] not in a["drop"]:
            continue
        if not 0.08 < (l["y"] + l["y1"]) / 2 / img_h < 0.92:
            continue                                # header/footer band: dropping is expected
        if re.search(r"[eoscan@]{9,}", l["text"].lower().replace(" ", "")):
            continue                                # dotted ornament read as "@eeeoe..."
        if tsv_words:   # show-through ghost lines read at 18-40% confidence, printed lines at 94-100%
            c = [w["conf"] for w in tsv_words if w["block"] == l["block"] and l["y"] - 2 <= w["y"] <= l["y1"]
                 and l["x"] - 2 <= w["x"] <= l["x1"]]
            if c and sum(c) / len(c) < 60:
                continue
        toks = [w.lower() for w in re.findall(r"[A-Za-z]+", l["text"])]
        # an English word list, not the books' own vocabulary: that holds OCR junk ("arent", "aat"), and
        # show-through ghost lines on thin paper would count as text
        real = [w for w in toks if len(w) >= 3 and english_word(w)]
        if len(real) < 2 or len(real) < 0.6 * len(toks):
            continue                                # ornament/garbage line
        if sum(w in md_words for w in real) >= 0.8 * len(real):
            continue                                # words are on the page (e.g. re-added as a heading)
        out.append(l["text"][:40])
    return out


def word_checks(slug: str, fm: int, md: str, min_conf: float = 92) -> list:
    """Single-word checks against Tesseract's confident words (catches silent rewrites that a
    run-based check can't see): confident witness words absent from the page, and numbers that
    differ between witness and page."""
    tsv_p = book_dir(slug) / "ocr" / f"{fm:04d}.tsv"
    if not tsv_p.exists():
        return []
    ws, _ = parse_tsv(tsv_p.read_text(encoding="utf-8"))
    img_h = page_height(slug, fm)
    # running heads and folios (short lines at the top/bottom edge) are removed on purpose,
    # and so is every line the annotation dropped (D) or rebuilt (T/R)
    line_len = Counter((w["block"], w["par"], w["line"]) for w in ws)
    keys = list(dict.fromkeys((w["block"], w["par"], w["line"]) for w in ws))
    key_n = {k: i for i, k in enumerate(keys, 1)}
    excl, _ = ann_excluded(slug, fm)
    ws = [w for w in ws if key_n[(w["block"], w["par"], w["line"])] not in excl
          and (line_len[(w["block"], w["par"], w["line"])] > 5
               or 0.12 < (w["y"] + w["h"] / 2) / img_h < 0.88)]
    md_l = md.lower().replace("’", "'")
    md_words = set(re.findall(r"[a-z0-9']+", md_l))
    md_join = re.sub(r"[^a-z0-9]", "", md_l)
    missing, nums_w = [], []
    for i, w in enumerate(ws):
        tok = w["text"]
        prev = ws[i - 1]["text"] if i else ""
        if tok.endswith("-") or prev.endswith("-"):
            continue                                   # line-end hyphenation
        if re.fullmatch(r"\d[\d,.]*\d|\d", tok.strip(".,;:()$%")) and w["conf"] >= 85:
            nums_w.append(re.sub(r"[^0-9]", "", tok))
        core = re.sub(r"[^a-z']", "", tok.lower().replace("’", "'")).strip("'")
        if w["conf"] < min_conf or len(core) < 3 or not tok[0].isalpha():
            continue
        if core not in md_words and core.replace("'", "") not in md_join:
            # a word with digits or inner marks ('MP3s', 'pre-1920s', 'QA76.73', a URL, a postcode): its letters
            # alone are no word of the page, but the whole token is there
            if re.sub(r"[^a-z0-9]", "", tok.lower()) in md_join:
                continue
            # the witness itself takes h for b (and b for h) in italic type ('bortorum', 'Dablia'): the page
            # has the word when one such swap gives it
            if any(core[:i] + sw + core[i + 1:] in md_words for i, ch in enumerate(core)
                   for sw in ({"b": "h", "h": "b"}.get(ch),) if sw):
                continue
            missing.append(tok)
    why = []
    if missing:
        why.append(f"{len(missing)} word(s) read by OCR are not on the page: {', '.join(missing[:6])}")
    md_nums = set(re.sub(r"[^0-9]", "", n) for n in re.findall(r"\d[\d,.]*\d|\d", md))
    bad = [n for n in nums_w if n and n not in md_nums]
    if bad:
        why.append(f"number(s) read by OCR are not on the page: {', '.join(bad[:6])}")
    return why


def norm_line(s: str) -> str:
    return re.sub(r"[^a-z0-9 ]+", "", s.lower()).strip()


def same_text(root, a: int, b: int) -> bool:
    """Two scans of one page read as the same text. The image hash alone (prep, `dhash`) also matches different
    pages in one layout (index pages, recipe pages), so the text must agree too."""
    import difflib

    def words(fm):
        for sub, pat in (("draft", r"(?m)^L\d+:\s?(.*)$"), ("ocr", None)):
            p = root / sub / f"{fm:04d}.txt"
            if p.exists():
                t = p.read_text(encoding="utf-8", errors="replace")
                return re.findall(r"\w+", (" ".join(re.findall(pat, t)) if pat else t).lower())
        return []

    wa, wb = words(a), words(b)
    if not wa or not wb:                    # nothing to compare: keep the image's verdict
        return True
    return difflib.SequenceMatcher(None, wa, wb, autojunk=False).ratio() >= 0.85


def verify_ctx(slug: str) -> dict:
    """What every page check of a book shares (cv facts, the main page offset, running large-print lines)."""
    root = book_dir(slug)
    cv_file = root / "cv.json"
    cvd = json.loads(cv_file.read_text(encoding="utf-8")) if cv_file.exists() else {"pages": {}, "duplicates": []}
    cvd = dict(cvd, duplicates=[(a, b) for a, b in cvd.get("duplicates", []) if same_text(root, a, b)])
    cv = cvd["pages"]
    votes = page_offsets(cv)
    offsets = [o for o, n in votes.most_common(1) if n >= 3]   # one dominant offset (noise can't win)
    # large-print lines repeated on many pages are running heads, not headings
    hl_count = Counter(norm_line(h) for c in cv.values() for h in c.get("heading_lines", []))
    header_lines = {h for h, n in hl_count.items() if n >= max(3, len(cv) // 10)}
    return {"root": root, "cvd": cvd, "cv": cv, "votes": votes, "offsets": offsets, "header_lines": header_lines}


def page_why(slug: str, fm: int, ctx: dict, raw: str = None, min_cover=0.85, max_extra=0.25, min_words=30) -> tuple:
    """(row, reasons) for ONE page: its rendered Markdown (raw, default md/NNNN.md) against the witness.
    Used by verify (whole book) and by pagecheck (a reviewer's own pages, right after it wrote them)."""
    root, cv, offsets, header_lines = ctx["root"], ctx["cv"], ctx["offsets"], ctx["header_lines"]
    if raw is None:
        md_p = root / "md" / f"{fm:04d}.md"
        if not md_p.exists():
            return None, ["missing md"]
        raw = md_p.read_text(encoding="utf-8")
    is_toc = "@@TOC" in raw
    md = "\n".join(ln for ln in raw.splitlines() if not ln.startswith("@@"))
    lw, mw = words(witness_text(slug, fm)), words(md)
    row = {"fm": fm, "layer_words": len(lw), "md_words": len(mw)}
    lay = book_dir(slug) / "layout" / f"{fm:04d}.json"
    layout = {b["label"] for b in json.loads(lay.read_text(encoding="utf-8"))["boxes"]} \
        if lay.exists() else None
    c = cv.get(str(fm))
    if c:     # large print that region OCR never read (a mirrored edge tab, "XEDNI") is not text
        region_txt = norm_line(witness_text(slug, fm))
        c = dict(c, heading_lines=[h for h in c.get("heading_lines", []) if norm_line(h) in region_txt])
    why = cv_checks(fm, raw, c, offsets, header_lines, ann_excluded(slug, fm)[1], layout) if c else []
    dropped = dropped_body_lines(slug, fm)
    if dropped:
        why.append(f"{len(dropped)} body line(s) dropped by D (printed text?): " + " | ".join(dropped[:3]))
    if "@@EMPTY" in raw and len(lw) > 40:
        why.append(f"marked empty, but OCR read {len(lw)} words")
    if len(lw) >= min_words and not is_toc and "@@EMPTY" not in raw:
        row["cover"] = round(coverage(lw, mw), 3)          # omission check
        row["support"] = round(coverage(mw, lw), 3)        # invention check
        if row["cover"] < min_cover:
            why.append(f"only {row['cover']:.0%} of the OCR words found (skipped text?)")
        if 1 - row["support"] > max_extra:
            why.append(f"{1 - row['support']:.0%} of the Markdown words not read by OCR (invented?)")
        why += word_checks(slug, fm, md)
        dup = [ln for ln, n in Counter(l.strip() for l in md.splitlines()
                                       if len(l.strip()) > 40).items() if n > 1]
        if dup:
            why.append(f"{len(dup)} repeated long line(s)")
    elif len(lw) < min_words and len(mw) > 60 and not is_toc:
        why.append(f"OCR read almost nothing, but the Markdown has {len(mw)} words")
    return row, why


def verify(slug: str, min_cover=0.85, max_extra=0.25, min_words=30) -> list:
    """Check every page of a book; write work/<slug>/verify.json; return the flagged pages."""
    ctx = verify_ctx(slug)
    root, cvd, votes = ctx["root"], ctx["cvd"], ctx["votes"]
    rows, flagged = [], []
    for fm in manifest(slug)["pages"]:
        row, why = page_why(slug, fm, ctx, None, min_cover, max_extra, min_words)
        if row is None:
            flagged.append({"fm": fm, "why": "missing md"})
            continue
        if why:
            flagged.append({"fm": fm, "why": "; ".join(why)})
        rows.append(row)

    for a, b in cvd.get("duplicates", []):
        flagged.append({"fm": b, "why": f"looks like a duplicate scan of File-Marker {a}"})
    (root / "verify.json").write_text(json.dumps({"rows": rows, "flagged": flagged,
                                                  "page_offsets": votes.most_common(5)}, indent=2),
                                      encoding="utf-8")
    return flagged
