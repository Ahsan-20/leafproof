"""PaddleOCR-VL blocks -> the draft format (part of `leafproof prep`).

The reader (PaddleOCR-VL, work/<slug>/vl/NNNN.json) reads a page much better than Tesseract and in reading order,
but it gives whole paragraphs without word boxes and can drop or invent text. So this module
  1. keeps its text blocks in reading order, without running heads and page numbers, LaTeX turned into plain glyphs;
  2. splits each paragraph into printed lines by aligning its words to Tesseract's, so every draft line has a box;
  3. checks every reader word against Tesseract and PP-OCRv6: disagreements, words neither read and words the
     reader lacks become `# check` hints; page signals go to vlcheck/NNNN.json for triage;
  4. writes ocr/NNNN.tsv + regions/NNNN.json in Tesseract's format (Tesseract's own are kept as .tess.*).
A page without reader output, or where the reader seems to loop, falls back to Tesseract or PP-OCRv6 (`fallback`).
Labels inside drawings come from the region OCR, since the reader leaves pictures empty.
"""
import difflib
import html
import json
import re
from collections import Counter

from .imaging import parse_tsv
from .workspace import book_dir, manifest

EDGE_LABELS = {"header", "footer", "number", "header_image", "footer_image"}
PICTURE_LABELS = {"image", "chart", "seal", "header_image", "footer_image"}
HEADER = "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext"
FRACTION_GLYPH = {"1/2": "½", "1/4": "¼", "3/4": "¾", "1/8": "⅛", "3/8": "⅜", "5/8": "⅝", "7/8": "⅞",
                  "1/3": "⅓", "2/3": "⅔"}
SUP = str.maketrans("0123456789+-", "⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻")
SUB = str.maketrans("0123456789+-", "₀₁₂₃₄₅₆₇₈₉₊₋")
UNSUB = str.maketrans("₀₁₂₃₄₅₆₇₈₉", "0123456789")
UNSUP = str.maketrans("⁰¹²³⁴⁵⁶⁷⁸⁹", "0123456789")
CONF_SUPPORTED, CONF_UNSUPPORTED = 95.0, 55.0


# ---------------------------------------------------------------- 1 text
def _frac(num: str, den: str) -> str:
    return FRACTION_GLYPH.get(f"{num}/{den}") or f"{num}/{den}"


def _mixed(whole, frac: str) -> str:
    """'2' + '½' -> '2½'; '2' + '3/16' -> '2 3/16' (glued, 23/16 would read as another number)."""
    return frac if not whole else whole + ("" if frac in GLYPH_FRACTION else " ") + frac


def _math(m) -> str:
    """One $...$ span -> plain text: \\frac{3}{4} -> ¾, 7\\frac{1}{2} -> 7½, \\times -> x, ^{2} -> ²,
    ^{\\circ} -> °, ^{\\circledR} -> ®. Anything else loses its LaTeX marks but keeps its characters."""
    t = m.group(1).strip()
    t = re.sub(r"\\[dt]?frac\s*\{\s*(\d+)\s*\}\s*\{\s*(\d+)\s*\}", lambda f: _frac(f.group(1), f.group(2)), t)
    t = re.sub(r"\^\s*\{?\s*(\d+)\s*\}?\s*/\s*_\s*\{?\s*(\d+)\s*\}?", lambda f: _frac(f.group(1), f.group(2)), t)   # ^{1}/_{2}
    t = re.sub(r"\^\s*\{\s*(\d+)\s*/\s*(\d+)\s*\}", lambda f: _frac(f.group(1), f.group(2)), t)                   # ^{1/4}
    t = re.sub(r"\^\s*\{\s*\\circ\s*\}|\^\s*\\circ|\\circ\b|\\degree\b", "°", t)
    t = re.sub(r"\^\s*\{\s*\\(?:circledR|textregistered)\s*\}|\\(?:circledR|textregistered)\b", "®", t)
    t = re.sub(r"\^\s*\{\s*\\(?:texttrademark|text\{TM\})\s*\}|\\texttrademark\b", "™", t)
    t = re.sub(r"\\copyright\b|\\textcopyright\b", "©", t)
    t = re.sub(r"\^\s*\{\s*([0-9+-]+)\s*\}|\^([0-9])", lambda s: (s.group(1) or s.group(2)).translate(SUP), t)
    t = re.sub(r"\^\s*\{+\s*([^{}0-9]{1,3})\s*\}+", r"\1", t)          # ^{{*}} -> * (a note mark)
    t = re.sub(r"_\s*\{\s*([0-9+-]+)\s*\}|_([0-9])", lambda s: (s.group(1) or s.group(2)).translate(SUB), t)  # H_{2}O
    t = re.sub(r"\\times\b", "x", t)
    t = re.sub(r"\\(?:div)\b", "÷", t)
    t = re.sub(r"\\(?:pm)\b", "±", t)
    t = re.sub(r"\\(?:cdot)\b", "·", t)
    t = re.sub(r"\\(?:le|leq)\b", "≤", t)
    t = re.sub(r"\\(?:ge|geq)\b", "≥", t)
    t = re.sub(r"\\(?:ne|neq)\b", "≠", t)
    t = re.sub(r"\\%", "%", t)
    t = re.sub(r"\\(?:text|mathrm|mathbf|textbf|operatorname|mathit)\s*\{([^{}]*)\}", r"\1", t)
    t = re.sub(r"\\[a-zA-Z]+", "", t)
    t = t.replace("{", "").replace("}", "").replace("\\", "")
    t = re.sub(r"(?<=\d)\s+(?=[½¼¾⅛⅜⅝⅞⅓⅔])", "", t)         # "1 ½" inside one span = 1½
    return re.sub(r"\s+", " ", t).strip()


def plain(text: str) -> str:
    """VL block text -> plain book text (no LaTeX, no HTML entities)."""
    t = html.unescape(text or "")
    # a line break VL writes as the two characters '\n' inside table cells ('SERVERS\nNight');
    # LaTeX commands (\neq, \nu, \nabla, \not) stay for _math
    t = re.sub(r"\\n(?!(?:eq|e|u|abla|ot|i)\b)", " ", t)
    t = re.sub(r"\\textsuperscript\s*\{([^{}]*)\}", r" \1", t)   # "1\textsuperscript{Install the...}" (step text)
    # a $...$ span is LaTeX only when VL wrote it as math (' $ x $' spacing or LaTeX marks inside): money in
    # plain text is not ('up to $500 ... up to $10,000' must keep both dollar signs)
    t = re.sub(r"\${1,2}([^$]{1,200}?)\${1,2}",
               lambda m: _math(m) if re.search(r"[\\^_{}]", m.group(1)) or (m.group(1)[:1].isspace()
                                                                             and m.group(1)[-1:].isspace())
               else m.group(0), t)
    # a fraction VL writes as a superscript numerator outside the math span: '2 $ ^{1} $/2' -> '2½', '22¹/2-degree',
    # ' $ {}^{23} $/{32}' -> '23/32'. Not after a letter ('a³/¹⁶-in.': a lost space or a lost word,
    # left for the reviewer to see)
    t = re.sub(r"(?<![A-Za-z\d])(?:(\d{1,3})\s?)?([⁰¹²³⁴⁵⁶⁷⁸⁹]{1,2})\s?/\s?\{?(\d{1,2}|[⁰¹²³⁴⁵⁶⁷⁸⁹]{1,2}|[₀₁₂₃₄₅₆₇₈₉]{1,2})\}?(?![\d⁰¹²³⁴⁵⁶⁷⁸⁹₀₁₂₃₄₅₆₇₈₉])",
               lambda f: _mixed(f.group(1), _frac(f.group(2).translate(UNSUP), f.group(3).translate(UNSUP).translate(UNSUB))), t)
    t = re.sub(r"(?<=\w)\s+(?=[⁰¹²³⁴⁵⁶⁷⁸⁹®™°]+(?!\w))", "", t)   # "645mm $ ^{2} $" -> "645mm²", "HOMEOWNER®"
    # a whole number before a glyph fraction is one mixed number: "1 $\frac{1}{4}$" -> "1¼"
    return re.sub(r"(?<![\d.,/])(\d{1,3}) (?=[½¼¾⅛⅜⅝⅞⅓⅔](?![\d]))", r"\1", t)


def table_rows(content: str) -> list:
    """VL table HTML -> rows of cell texts on one grid: a colspan cell is followed by empty cells, a rowspan
    cell leaves its column empty in the rows below (without that, every row under a row-spanning cell such as
    'Water Meter' shifts one column left)."""
    rows, below = [], {}                               # column -> rows still covered by a rowspan above
    for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", content, flags=re.S | re.I):
        row = []

        def fill():
            while below.get(len(row), 0) > 0:
                below[len(row)] -= 1
                row.append("")
        for m in re.finditer(r"<t([dh])([^>]*)>(.*?)</t\1>", tr, flags=re.S | re.I):
            fill()
            cell = plain(re.sub(r"<[^>]+>", " ", m.group(3)))
            col = len(row)
            row.append(re.sub(r"\s+", " ", cell).strip())
            cs = re.search(r"colspan=\"?(\d+)", m.group(2))
            rs = re.search(r"rowspan=\"?(\d+)", m.group(2))
            for c in range(col, col + (int(cs.group(1)) if cs else 1)):
                if c > col:
                    row.append("")
                if rs and int(rs.group(1)) > 1:
                    below[c] = int(rs.group(1)) - 1
        fill()
        if row:
            rows.append(row)
    return rows


def edge_key(text: str) -> str:
    """Running-head identity: letters only ('CHAPTER 3 DECKS 47' and 'CHAPTER 3 DECKS 49' are one head)."""
    return re.sub(r"[^a-z]", "", plain(text).lower())


def side_tab(b: dict, W: float) -> bool:
    """A narrow text block at the far left/right edge: a chapter tab (or a vertical photo credit). VL labels
    the same tab aside_text on one page and vision_footnote on the next."""
    x0, x1 = b["block_bbox"][0], b["block_bbox"][2]
    return b["block_label"] in {"aside_text", "vision_footnote", "footnote", "text", "paragraph_title"} \
        and (x1 - x0) < 0.08 * W and (x0 > 0.88 * W or x1 < 0.12 * W)


def vl_blocks(data: dict, edge_pages=None) -> list:
    """Kept VL blocks in reading order: dicts {label, bbox, paras: [str], rows (tables)}.
    edge_pages: edge_key -> number of pages of the book with that text at the top/bottom edge. VL labels
    a title at the top of a page 'header' ("A Practical Guide" on a cover); edge text no other page
    repeats is kept (flagged 'edge_unique'), never dropped silently. Page numbers are always dropped."""
    W, H = data["width"], data["height"]
    # merge_layout_blocks (built in, default on) puts a paragraph that runs on into the next column on the
    # group's FIRST block and leaves the other members empty: the block covers every box of its group
    groups = {}
    for b in data["parsing_res_list"]:
        groups.setdefault(b.get("group_id"), []).append([float(v) for v in b["block_bbox"]])
    out = []
    for b in data["parsing_res_list"]:
        lab, (_, y0, _, y1) = b["block_label"], b["block_bbox"]
        cy = (y0 + y1) / 2
        edge_unique = False
        if lab in EDGE_LABELS and (cy < 0.12 * H or cy > 0.88 * H):
            k = edge_key(b.get("block_content") or "")
            if edge_pages is None or lab == "number" or len(k) < 4 or edge_pages.get(k, 0) > 1 \
                    or re.fullmatch(r"[ivxlc]+", k):
                continue                               # running head/foot, page number (regions.select)
            edge_unique = len((b.get("block_content") or "").split()) < 8   # a long one is a caption
            if not edge_unique:
                lab = "text"
        if side_tab(b, W):
            # a chapter tab repeats on many pages; a vertical photo credit on the edge ("Jane Doe garden,
            # Springfield") is unique: kept and flagged, never dropped silently
            k = edge_key(b.get("block_content") or "")
            if edge_pages is None or len(k) < 4 or edge_pages.get(k, 0) > 1:
                continue
            edge_unique = True
        content = b.get("block_content") or ""
        if lab in PICTURE_LABELS and not content.strip():
            continue
        boxes = groups.get(b.get("group_id")) if b.get("group_id") is not None else None
        blk = {"label": lab, "bbox": [float(v) for v in b["block_bbox"]], "raw": content,
               "boxes": boxes or [[float(v) for v in b["block_bbox"]]], "edge_unique": edge_unique}
        if lab == "table" and "<tr" in content.lower():
            blk["rows"] = table_rows(content)
            blk["paras"] = [" ".join(c for c in r if c) for r in blk["rows"]]
        else:
            blk["paras"] = [p for p in (plain(x).strip() for x in content.split("\n")) if p]
        if blk["paras"]:
            out.append(blk)
    # a box inside another box whose text that block already starts with was read twice (a title box inside
    # the paragraph box: "E. Outdoor surfaces must endure" comes out twice)
    def inside(a, b):
        ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0])) * max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
        return ix > 0.4 * max(1.0, (a[2] - a[0]) * (a[3] - a[1]))
    dup = set()
    for i, a in enumerate(out):
        ka = re.sub(r"\W", "", " ".join(a["paras"]).lower())
        for j, b in enumerate(out):
            if i != j and j not in dup and len(ka) >= 8 and inside(a["bbox"], b["bbox"]) \
                    and re.sub(r"\W", "", " ".join(b["paras"]).lower()).startswith(ka) and len(b["paras"][0]) > len(a["paras"][0]):
                dup.add(i)
                break
    return [b for i, b in enumerate(out) if i not in dup]



# ---------------------------------------------------------------- 2 OCR words (Tesseract region OCR, PP-OCRv6)
VL_MARK = "#\tvl_draft"          # second TSV row: this ocr/NNNN.tsv is built here (parse_tsv skips it)
FRAC_CHARS = "½¼¾⅛⅜⅝⅞⅓⅔"


def key(t: str) -> str:
    """Comparison key: letters and digits only; a printed '×' is the OCR's 'x' (2×4 / 2x4). A glyph fraction
    keeps its digits (½ -> '12', as OCR's '1/2'): with an empty key a VL '½' would pass as punctuation and even
    match Tesseract's '%', so a wrong fraction would never be flagged."""
    t = "".join(GLYPH_FRACTION.get(c, c) for c in t)
    return re.sub(r"[^a-z0-9]", "", t.lower().replace("×", "x").translate(UNSUB))


def tess_files(slug: str, fm: int):
    """(tsv path, regions path) of Tesseract's region OCR. regions.run writes ocr/NNNN.tsv; the first
    vl_draft run moves it to ocr/NNNN.tess.tsv (a later regions.run writes a fresh one again)."""
    o, r = book_dir(slug) / "ocr", book_dir(slug) / "regions"
    tsv, tess = o / f"{fm:04d}.tsv", o / f"{fm:04d}.tess.tsv"
    reg, treg = r / f"{fm:04d}.json", r / f"{fm:04d}.tess.json"
    if tsv.exists() and VL_MARK not in tsv.read_text(encoding="utf-8")[:200]:
        tsv.replace(tess)
        if reg.exists():
            reg.replace(treg)
    return tess, treg


def witness_words(slug: str, fm: int) -> list:
    """PP-OCRv6 lines (witness/NNNN.json) as words, x spread by characters (like regions.witness_labels)."""
    p = book_dir(slug) / "witness" / f"{fm:04d}.json"
    if not p.exists():
        return []
    out = []
    for ln in json.loads(p.read_text(encoding="utf-8"))["lines"]:
        x0, y0, x1, y1 = ln["box"]
        text = ln["text"].strip()
        per = (x1 - x0) / max(1, len(text))
        pos = 0
        for tok in text.split():
            at = text.index(tok, pos)
            pos = at + len(tok)
            out.append({"text": tok, "conf": round(100 * ln["score"], 1), "x": int(x0 + at * per), "y": int(y0),
                        "w": max(1, int(len(tok) * per)), "h": int(y1 - y0)})
    return out


def center_in(w: dict, b, pad=0.0) -> bool:
    cx, cy = w["x"] + w["w"] / 2, w["y"] + w["h"] / 2
    return b[0] - pad <= cx <= b[2] + pad and b[1] - pad <= cy <= b[3] + pad


def bag(words: list) -> set:
    """Keys of OCR words plus joins of neighbours: 'instal-' + 'lation', 'and a' read as 'anda'."""
    ks = [key(w["text"]) for w in words]
    out = {k for k in ks if k}
    out |= {a + b for a, b in zip(ks, ks[1:]) if a and b}
    return out


GLYPH_FRACTION = {v: k for k, v in FRACTION_GLYPH.items()}


def frac_keys(text: str) -> set:
    """Fractions in OCR text as 'whole+n/d'. PP-OCRv6 reads a glyph with its whole number glued on
    ('11/2-in.' = 1½, '223/4' = 22¾), so every split of the digits before the slash counts."""
    out = set()
    for m in re.finditer(r"(\d*)([½¼¾⅛⅜⅝⅞⅓⅔])", text):
        out.add(f"{m.group(1)}+{GLYPH_FRACTION[m.group(2)]}")
        if m.group(1).endswith("1"):                   # witness '31½' for 3½ (a stray 1 before the glyph)
            out.add(f"{m.group(1)[:-1]}+{GLYPH_FRACTION[m.group(2)]}")
    # a glyph read without its slash: '14-inch' = ¼-inch, '314' = 3¼ (only ever compared inside an aligned run)
    for m in re.finditer(r"(?<![\d/])(\d{0,2}?)(12|14|34|18|38|58|78)(?![\d/])", text):
        out.add(f"{m.group(1)}+{m.group(2)[0]}/{m.group(2)[1]}")
    for m in re.finditer(r"(\d+)/(\d{1,2})(?!\d)", text):
        digits, den = m.group(1), int(m.group(2))
        for k in range(len(digits)):
            num = digits[k:]
            if len(num) <= 2 and 0 < int(num) < den:
                out.add(f"{digits[:k]}+{num}/{den}")
    return out


def supported(tok: str, keys: set, fracs: set, real=frozenset()) -> bool:
    """A VL word some OCR engine also read here. Numbers must match exactly; a glyph fraction only when an
    OCR read the same fraction (the reader can take ⅛ for ½); a near-miss spelling only when the OCR
    word is not a real word (OCR noise 'bearns' supports 'beams'; a real 'toe' never supports 'toes').
    `real`: OCR keys known to be words beyond the English list (the book's own words, sure Tesseract reads),
    so that Tesseract's confident 'hayrack' does not back VL's 'bayrack'."""
    k = key(tok)
    if any(c in FRAC_CHARS for c in tok):
        return bool(frac_keys(tok) & fracs)
    if not k:
        return True                                     # punctuation only
    if k in keys:
        return True
    if re.search(r"\d", k) or len(k) < 4:
        return False
    from rapidfuzz import fuzz

    from .vocabulary import english_word
    return any(abs(len(x) - len(k)) <= 2 and fuzz.ratio(k, x) >= 84 and x not in real and not english_word(x)
               for x in keys)


def dehyphen(words: list) -> list:
    """OCR words with line-end hyphens joined: 'spe-' + 'cies).' -> 'species).' (VL joins them)."""
    out = []
    for w in words:
        if out and re.search(r"[A-Za-z]-$", out[-1]["text"]) and w["text"][:1].isalpha():
            out[-1] = dict(out[-1], text=out[-1]["text"][:-1] + w["text"])
        else:
            out.append(w)
    return out


def support_flags(toks: list, engines: list) -> list:
    """Per VL word: True when an OCR engine read the same word AT THAT PLACE (aligned, not just somewhere in
    the box: VL can write 'for your' where both engines read 'for you'). A run that differs only in
    spacing or hyphenation ('instal- lation') counts; inside a differing run each word gets supported()
    against the OCR words of that run (fractions, OCR noise)."""
    kt = [key(t) for t in toks]
    per, alt = [], []                                   # per engine: support flags, its own word where it differs
    for ei, eng in enumerate(map(dehyphen, engines)):
        s, a = [not k for k in kt], [None] * len(kt)    # punctuation only: nothing to check
        ke = [key(w["text"]) for w in eng]
        sm = difflib.SequenceMatcher(None, kt, ke, autojunk=False)
        for op, i1, i2, j1, j2 in sm.get_opcodes():
            if op == "equal" or (op == "replace" and "".join(kt[i1:i2]) == "".join(ke[j1:j2])):
                for i in range(i1, i2):
                    s[i] = True
            elif op == "replace":
                span = eng[j1:j2]
                keys, fracs = bag(span), frac_keys(" ".join(w["text"] for w in span))
                real = {k for w in span for k in [key(w["text"])]
                        if k in BOOK_WORDS or (ei == 0 and len(engines) == 2 and w.get("conf", 0) >= 90)}
                for i in range(i1, i2):
                    s[i] = s[i] or supported(toks[i], keys, fracs, real)
                    if i2 - i1 == j2 - j1:
                        a[i] = eng[j1 + i - i1]
        per.append(s)
        alt.append(a)
    sup = [any(s[i] for s in per) for i in range(len(kt))]
    # PP-OCRv6 and PaddleOCR-VL share some misreads (h read as b in some caption fonts: 'beirloom',
    # 'bollies', 'bedge', where Tesseract reads 'heirloom'). When only the witness backs VL and Tesseract
    # read a real word there that VL's word is not, the two Paddle readers do not outvote it: flagged.
    if len(per) == 2:
        from .vocabulary import english_word
        # Tesseract's word counts as real when English, a word VL itself writes elsewhere in the book, or read with
        # high confidence (rare names: 'muhlenbergia', 'hayrack'); VL's word only when English (VL repeats its own
        # misread: 'beirloom' on several pages)
        def real(w):
            k = key(w["text"])
            return len(k) >= 3 and k.isalpha() and (k in BOOK_WORDS or english_word(k) or w.get("conf", 0) >= 90)
        for i, k in enumerate(kt):
            t = alt[0][i]
            if sup[i] and not per[0][i] and per[1][i] and t and key(t["text"]) != k and real(t) \
                    and not (k.isalpha() and english_word(k)):
                sup[i] = False
            # both engines read the same other word: never OCR noise (VL 'www.exampel.com', Tesseract and
            # PP-OCRv6 'www.exampie.com'), so the near-miss rule must not let VL outvote two agreeing readers
            w0, w1 = alt[0][i], alt[1][i]
            if sup[i] and w0 and w1 and key(w0["text"]) == key(w1["text"]) != k and key(w0["text"]):
                sup[i] = False
    return sup


BOOK_WORDS = set()      # words VL wrote 2+ times in the whole book (set by run): a book's own names count as real
# letters of the printed TOC titles and the book title (set by run): text only the witness read that is one of
# them is a running head or chapter tab ('TOOLS & SUPPLIES 77', 'Final Steps'; such hints were on flagged pages
# with no real difference). A chapter opener whose title only the witness read is still flagged:
# triage.toc_starts_unmatched.
HEAD_TITLES = set()


def head_titles(slug: str) -> set:
    import yaml

    from .triage import toc_rows
    out = {edge_key(r["title"]) for r in toc_rows(slug)}
    p = book_dir(slug) / "meta.yaml"
    title = (yaml.safe_load(p.read_text(encoding="utf-8")) or {}).get("Title", "") if p.exists() else ""
    out |= {edge_key(t) for t in str(title).split(":")}
    return {t for t in out if len(t) >= 8}


# ---------------------------------------------------------------- 3 lines
def split_lines(tokens: list, src: list) -> list:
    """Assign each VL token to a printed line of `src` (OCR words of the same box, in reading order).
    Returns, per token, (line index, matched src word or None). Tokens between matches follow the
    matched ones; line indexes never go back."""
    lines = list(dict.fromkeys(w["_line"] for w in src))
    li = {k: i for i, k in enumerate(lines)}
    sm = difflib.SequenceMatcher(None, [key(t) for t in tokens], [key(w["text"]) for w in src], autojunk=False)
    out = [None] * len(tokens)
    for op, i1, i2, j1, j2 in sm.get_opcodes():
        for i in range(i1, i2):
            if op == "equal":
                out[i] = (li[src[j1 + i - i1]["_line"]], src[j1 + i - i1])
            elif op == "replace":
                j = j1 + (i - i1) * (j2 - j1) // max(1, i2 - i1)
                out[i] = (li[src[min(j, j2 - 1)]["_line"]], None)
    last = 0
    for i, o in enumerate(out):                        # VL-only words stay on the line before them
        if o is None:
            nxt = next((x[0] for x in out[i + 1:] if x), last)
            out[i] = (last if i else nxt, None)
        last = max(last, out[i][0])
        out[i] = (last, out[i][1])
    return out


def place(tokens: list, line_boxes: dict, assign: list, lh: float) -> list:
    """Word boxes: an OCR-matched word keeps the OCR box; the others are spread over their line by
    characters. x strictly increases inside a line (parse_tsv sorts a line's words by x)."""
    words, by_line = [], {}
    for t, (ln, m) in zip(tokens, assign):
        by_line.setdefault(ln, []).append((t, m))
    for ln, items in by_line.items():
        x0, y0, x1, y1 = line_boxes[ln]
        total = sum(len(t) + 1 for t, _ in items)
        pos, last_x = 0, -1
        for t, m in items:
            if m is not None:
                x, w = m["x"], m["w"]
            else:
                x = int(x0 + (x1 - x0) * pos / max(1, total))
                w = max(1, int((x1 - x0) * len(t) / max(1, total)))
            x = max(x, last_x + 1)
            last_x = x
            pos += len(t) + 1
            words.append({"line": ln, "text": t, "x": x, "y": int(y0), "w": w, "h": max(1, int(y1 - y0)),
                          "matched": m is not None})
    return words


def wrap(tokens: list, bbox, lh: float) -> tuple:
    """Lines for a box no OCR engine read (synthetic, by box height)."""
    x0, y0, x1, y1 = bbox
    n = max(1, min(len(tokens), round((y1 - y0) / (1.3 * lh))))
    per = -(-sum(len(t) + 1 for t in tokens) // n)
    assign, boxes, ln, used = [], {}, 0, 0
    for t in tokens:
        if used and used + len(t) > per and ln < n - 1:
            ln, used = ln + 1, 0
        used += len(t) + 1
        assign.append((ln, None))
    step = (y1 - y0) / n
    for k in range(n):
        boxes[k] = (x0, y0 + k * step, x1, y0 + k * step + min(step, lh))
    return assign, boxes


# ---------------------------------------------------------------- 4 page
def body_h(words: list) -> float:
    hs = sorted(w["h"] for w in words if w["text"].isalpha() and w["text"].islower() and len(w["text"]) > 2)
    return hs[len(hs) // 2] if hs else 20.0


def box_order(words: list, boxes: list, pad: float) -> list:
    """OCR words of one VL block in VL's order: by the block's boxes (a cross-column paragraph), then line
    by line top to bottom. Tesseract's own region order inside the box can differ (half of a paragraph comes
    first), and then the alignment loses the whole paragraph."""
    lines = {}
    for w in words:
        bi = next((i for i, x in enumerate(boxes) if center_in(w, x, pad)), len(boxes))
        lines.setdefault((bi, w["_line"]), []).append(w)
    def mid_y(ws):                                     # median word top: a drop cap starts its line one line up
        ys = sorted(w["y"] for w in ws)
        return ys[len(ys) // 2]
    order = sorted(lines, key=lambda k: (k[0], mid_y(lines[k]), min(w["x"] for w in lines[k])))
    return [w for k in order for w in sorted(lines[k], key=lambda w: w["x"])]


def capacity(bbox, lh: float) -> float:
    """Characters a box can hold at the page's body size (generous: small print, condensed type)."""
    w, h = max(1.0, bbox[2] - bbox[0]), max(1.0, bbox[3] - bbox[1])
    return (w / (0.30 * lh)) * max(1.0, h / (0.9 * lh))


def step_digits(toks: list, paras: list, src: list, tlab: dict, lh: float) -> int:
    """Step numerals regions.run put at the start of a region (badge digits, tall numerals: "9 Install...")
    that VL left out go in front of the VL word that follows them. Only a real badge reading (regions gives it
    confidence 50) or a tall numeral: a checkbox Tesseract read as '0' is neither."""
    added = 0
    for j, w in enumerate(src):
        if j and src[j - 1]["block"] == w["block"]:
            continue                                   # not the first word of its region
        if not re.fullmatch(r"[1-9]\d?", w["text"]) or tlab.get(w["block"]) == "table" or j + 1 >= len(src):
            continue
        if w["conf"] != 50.0 and w["h"] < 1.6 * lh:
            continue
        nxt = src[j + 1]
        if w["conf"] != 50.0 and nxt["block"] == w["block"] and w["x"] + w["w"] > nxt["x"] + 0.25 * lh \
                and abs(nxt["y"] - w["y"]) < lh:
            continue                                   # overlaps the next word: a ghost of its letter, not a numeral
                                                       # beside it ('4' inside 'Today')
        top = min(x["y"] for x in src if x["block"] == w["block"])
        if w["y"] - top > 2.5 * lh:
            continue                                   # a stray tall digit lower down, not a step badge
        sm = difflib.SequenceMatcher(None, [key(t) for t in toks], [key(x["text"]) for x in src], autojunk=False)
        at = None
        for a, b, size in sm.get_matching_blocks():
            if b <= j < b + size:
                at = -1                                # VL has it
                break
            if b <= j + 1 < b + size:
                at = a + (j + 1 - b)
                break
        # a step numeral opens a paragraph: never insert one mid-sentence (Tesseract can read the "a" that
        # starts a region as "8", which would give "... because of the 8 significant difference")
        opens = at == 0 or (at is not None and 0 < at < len(paras) and paras[at] != paras[at - 1])
        if at is not None and at >= 0 and opens and not re.fullmatch(r"\d{1,2}\.?", toks[at - 1] if at else ""):
            toks.insert(at, w["text"])
            paras.insert(at, paras[at] if at < len(paras) else (paras[-1] if paras else 0))
            added += 1
    return added


def witness_badges(slug: str, fm: int, lh: float) -> list:
    """Step badges the witness read: a whole witness line that is one 1-2 digit number, confident and at least
    1.8x the body size, not on a photo (a photo's callout number is no step). Tesseract misses many of them
    on the badge crop, where PP-OCRv6 reads them with full confidence."""
    d = book_dir(slug)
    p, lp = d / "witness" / f"{fm:04d}.json", d / "layout" / f"{fm:04d}.json"
    if not p.exists():
        return []
    pics = [b["bbox"] for b in (json.loads(lp.read_text(encoding="utf-8"))["boxes"] if lp.exists() else [])
            if b["label"] in PICTURE_LABELS]
    out = []
    for ln in json.loads(p.read_text(encoding="utf-8"))["lines"]:
        x0, y0, x1, y1 = ln["box"]
        if not re.fullmatch(r"[1-9]\d?", ln["text"].strip()) or ln["score"] < 0.95 or y1 - y0 < 1.8 * lh:
            continue
        cx, cy, a = (x0 + x1) / 2, (y0 + y1) / 2, (x1 - x0) * (y1 - y0)
        if any(q[0] <= cx <= q[2] and q[1] <= cy <= q[3] and (q[2] - q[0]) * (q[3] - q[1]) > 6 * a for q in pics):
            continue
        out.append({"text": ln["text"].strip(), "conf": round(100 * ln["score"], 1), "x": int(x0), "y": int(y0),
                    "w": int(x1 - x0), "h": int(y1 - y0), "_line": ("w", int(y0) // 8, 1)})
    return out


def badge_number(toks: list, paras: list, bbox, badges: list, lh: float, taken: set):
    """A witness badge beside the first line of a VL block whose step number VL left out goes in front of it:
    left of the block (a gap up to 2 lines) or in its top-left corner (VL's box took the badge and dropped the
    digit), top-aligned with the first line. A badge above the block is a photo's callout on some
    books and a step on others: left alone. -> the badge word used, or None."""
    if not toks or not re.match(r"[A-Z]", toks[0]) or re.fullmatch(r"\d{1,2}\.?", toks[0]):
        return None
    bx0, by0 = bbox[0], bbox[1]
    near = [w for w in badges if id(w) not in taken and w["text"] not in taken
            and -3.5 * lh <= bx0 - (w["x"] + w["w"]) <= 2.0 * lh and abs(w["y"] - by0) <= 1.0 * lh]
    if not near:
        return None
    w = min(near, key=lambda w: abs(bx0 - (w["x"] + w["w"])) + abs(w["y"] - by0))
    toks.insert(0, w["text"])
    paras.insert(0, paras[0] if paras else 0)
    taken.update((id(w), w["text"]))
    return w


def order_hint(blocks: list):
    """VL's reading order against the XY-cut order of regions.py: a pair of regions read the other way round.
    Neither is always right (content must not be scrambled), so the page is flagged."""
    seq = []
    for b in blocks:                                   # body paragraphs only: a caption's place is not a scramble
        if b.get("src") and b["label"] == "text" and len(b["toks"]) >= 12:
            c = {}
            for w in b["src"]:
                c[w["block"]] = c.get(w["block"], 0) + 1
            seq.append((max(c, key=c.get), b))
    for i in range(len(seq)):
        for j in range(i + 1, len(seq)):
            if seq[i][0] > seq[j][0]:
                a, b = seq[i][1]["toks"][:5], seq[j][1]["toks"][:5]
                return (f"# check page: VL reads '{' '.join(a)}...' before '{' '.join(b)}...', the layout OCR "
                        f"the other way round: check the reading order")
    return None


def build_page(slug: str, fm: int, edge_pages=None) -> dict:
    """Write ocr/NNNN.tsv + regions/NNNN.json from vl/NNNN.json; return the page's check record."""
    d = book_dir(slug)
    tess_p, treg_p = tess_files(slug, fm)
    tess_tsv = tess_p.read_text(encoding="utf-8") if tess_p.exists() else ""
    tess, _ = parse_tsv(tess_tsv)
    for w in tess:
        w["_line"] = (w["block"], w["par"], w["line"])
    tregions = json.loads(treg_p.read_text(encoding="utf-8")) if treg_p.exists() else []
    tlab = {r["block"]: r["label"] for r in tregions}
    wit = witness_words(slug, fm)
    for i, w in enumerate(wit):
        w["_line"] = ("w", w["y"] // 8, w["x"] // 4000)
    lh = body_h(tess) if tess else body_h(wit)
    rec = {"fm": fm, "fallback": None, "hints": [], "signals": {}}
    sig = {k: 0 for k in ("vl_words", "unsupported", "disagree", "dropped_runs", "recovered_lines",
                          "invented_blocks", "empty_text_regions", "tables", "figure_text", "loop",
                          "step_digits", "edge_kept", "order")}
    vp = d / "vl" / f"{fm:04d}.json"
    if not vp.exists():
        return fallback(slug, fm, rec, sig, "no VL reading")
    data = json.loads(vp.read_text(encoding="utf-8"))
    blocks = vl_blocks(data, edge_pages)
    filled = {b.get("group_id") for b in data["parsing_res_list"] if (b.get("block_content") or "").strip()}
    sig["empty_text_regions"] = sum(1 for b in data["parsing_res_list"] if b["block_label"] not in PICTURE_LABELS
                                    | EDGE_LABELS and not (b.get("block_content") or "").strip()
                                    and b.get("group_id") not in filled)
    n_vl = sum(len(p.split()) for b in blocks for p in b["paras"])
    n_tess = sum(1 for w in tess if re.search(r"[A-Za-z0-9]", w["text"]))
    sig["vl_words"] = n_vl
    tess_failed = None
    if n_vl > 2.5 * n_tess + 80:
        sig["loop"] = 1
        # Judged against Tesseract alone, about a third of the 'loops' are Tesseract reading (almost) nothing
        # (white text, a dark band, a photo page) while VL is right, and the Tesseract draft then has nothing
        # in it. So PP-OCRv6 decides which reader failed.
        n_wit = sum(1 for w in wit if re.search(r"[A-Za-z0-9]", w["text"]))
        why = f"VL has {n_vl} words, Tesseract {n_tess}, PP-OCRv6 {n_wit}"
        if not wit or n_vl > 2.5 * n_wit + 80:
            return fallback(slug, fm, rec, sig, why + " (loop?)", witness=True)
        tess_failed = why + " (Tesseract failed)"
    figure = [w for w in tess if tlab.get(w["block"]) == "figure_text"]
    body = [w for w in tess if tlab.get(w["block"]) != "figure_text"]
    hints, out_blocks = [], []
    used = set()                                       # ids of Tesseract words a VL block accounts for
    badges = witness_badges(slug, fm, lh)
    taken = {m.group(1) for b in blocks if b["label"] != "table" and b["paras"]
             for m in [re.match(r"(\d{1,2})\.?(?:\s|$)", b["paras"][0])] if m}   # numbers VL already has
    for b in blocks:
        pad = 0.6 * lh
        src = box_order([w for w in body if any(center_in(w, x, pad) for x in b["boxes"])], b["boxes"], pad)
        wsrc = box_order([w for w in wit if any(center_in(w, x, pad) for x in b["boxes"])], b["boxes"], pad)
        keys = bag(src) | bag(wsrc)
        fracs = frac_keys(" ".join(w["text"] for w in src + wsrc))
        toks = [t for p in b["paras"] for t in p.split()]
        para_of = [pi for pi, p in enumerate(b["paras"]) for _ in p.split()]
        if src and b["label"] != "table":
            sig["step_digits"] += step_digits(toks, para_of, src, tlab, lh)
        if badges and b["label"] != "table":
            bw = badge_number(toks, para_of, b["bbox"], badges, lh, taken)
            if bw:
                wsrc = [bw] + wsrc
                sig["step_digits"] += 1
        if b["label"] == "table":                      # OCR reads a grid in its own order: any cell of the table
            sup = [supported(t, keys, fracs) for t in toks]
        else:
            sup = support_flags(toks, [e for e in (src, wsrc) if e])
        n_alnum = sum(1 for t in toks if key(t))
        share = sum(s for t, s in zip(toks, sup) if key(t)) / max(1, n_alnum)
        chars = sum(len(p) for p in b["paras"])
        latex = bool(re.search(r"\\(?:begin|frac|left|right|displaystyle|mathrm)", b["raw"])) and share < 0.5
        cap = sum(capacity(x, lh) for x in b["boxes"])
        if (n_alnum >= 4 and share < 0.4 and (latex or chars > cap or not src + wsrc)) or chars > 3 * cap:
            sig["invented_blocks"] += 1                # text the box cannot hold, or LaTeX no OCR saw: left out
            hints.append(f"# check page: VL text no OCR read here was left out ('{' '.join(toks[:8])[:70]}...'): "
                         f"add it with A only if it is printed")
            continue
        for w in src:
            used.add(id(w))
        out_blocks.append({"label": b["label"], "bbox": b["bbox"], "b": b, "src": src, "wsrc": wsrc,
                           "toks": toks, "sup": sup, "keys": keys, "para_of": para_of})
    # OCR text outside every VL box (a paragraph VL skipped or saw as a picture): back as its own block
    vl_page = bag([{"text": t} for b in out_blocks for t in b["toks"]])
    lost = {}
    for w in body:
        if id(w) in used or not re.search(r"[A-Za-z0-9]{2}", w["text"]):
            continue
        lost.setdefault(w["_line"], []).append(w)
    rec_lines = []
    for ln, ws in lost.items():
        conf = sum(w["conf"] for w in ws) / len(ws)
        real = [w for w in ws if re.fullmatch(r"[A-Za-z][a-z’']{2,}|[A-Z]{3,}|\d[\d,./-]*", w["text"].strip(".,;:()\"“”"))]
        if conf >= 70 and (len(real) >= 2 or (real and len(key(real[0]["text"])) >= 5)) \
                and not all(key(w["text"]) in vl_page for w in real):
            rec_lines.append(ws)
    groups = []
    for ws in rec_lines:                              # consecutive lost lines of one Tesseract block = one block
        if groups and groups[-1][-1][0]["block"] == ws[0]["block"]:
            groups[-1].append(ws)
        else:
            groups.append([ws])
    extra = []
    for g in groups:
        ws = [w for line in g for w in line]
        extra.append({"label": "recovered", "lines": g,
                      "bbox": [min(w["x"] for w in ws), min(w["y"] for w in ws),
                               max(w["x"] + w["w"] for w in ws), max(w["y"] + w["h"] for w in ws)]})
        sig["recovered_lines"] += len(g)
    fig_blocks = {}
    for w in figure:
        # a drawing-label region that spans the captions VL read as text blocks: those words are VL's already
        # (otherwise every caption comes out twice)
        if any(center_in(w, x) for ob in out_blocks if ob["label"] not in PICTURE_LABELS for x in ob["b"]["boxes"]):
            continue
        fig_blocks.setdefault(w["block"], []).append(w)
    for bn, ws in fig_blocks.items():
        lines = list(dict.fromkeys(w["_line"] for w in ws))
        extra.append({"label": "figure_text", "lines": [[w for w in ws if w["_line"] == k] for k in lines],
                      "bbox": next((r["bbox"] for r in tregions if r["block"] == bn), [0, 0, 0, 0])})
        sig["figure_text"] += 1
    order = list(out_blocks)
    for e in sorted(extra, key=lambda e: (e["bbox"][1], e["bbox"][0])):
        ex0, ey0, ex1, _ = e["bbox"]
        above = [i for i, b in enumerate(order) if b["bbox"][1] <= ey0 + 2
                 and min(b["bbox"][2], ex1) - max(b["bbox"][0], ex0) > 0]
        order.insert(max(above) + 1 if above else 0, e)
    # write the TSV
    rows, regions, n_line = [HEADER, VL_MARK], [], 0
    for bi, b in enumerate(order, 1):
        regions.append({"block": bi, "label": b["label"], "bbox": [int(v) for v in b["bbox"]], "vl": True})
        if "lines" in b:                              # OCR-only block (recovered, figure labels)
            for li, ws in enumerate(b["lines"], 1):
                n_line += 1
                if b["label"] == "recovered":
                    hints.append(f"# check L{n_line:03d}: OCR-only text, VL skipped it: '{' '.join(w['text'] for w in ws)[:60]}' "
                                 f"(keep only if printed here)")
                for k, w in enumerate(sorted(ws, key=lambda w: w["x"]), 1):
                    rows.append(f"5\t1\t{bi}\t1\t{li}\t{k}\t{w['x']}\t{w['y']}\t{w['w']}\t{w['h']}\t{w['conf']}\t{w['text']}")
            continue
        toks, sup, src = b["toks"], b["sup"], b["src"] or b["wsrc"]
        if b["label"] == "table" and b["b"].get("rows"):
            sig["tables"] += 1
            lines, n_line = table_lines(b, lh, sup, rows, bi, n_line, hints)
            continue
        para_of = b["para_of"]                       # a new par (and line) for every VL paragraph
        first_line = n_line + 1
        if src:
            assign = split_lines(toks, src)
            lines = list(dict.fromkeys(w["_line"] for w in src))
            boxes = {}
            for i, k in enumerate(lines):
                ws = [w for w in src if w["_line"] == k]
                boxes[i] = (min(w["x"] for w in ws), min(w["y"] for w in ws),
                            max(w["x"] + w["w"] for w in ws), max(w["y"] + w["h"] for w in ws))
        else:
            assign, boxes = wrap(toks, b["bbox"], lh)
        words = place(toks, boxes, assign, lh)
        prev, li, k = None, 0, 0
        for i, w in enumerate(words):
            lk = (para_of[i], w["line"])
            if lk != prev:
                li, k, prev = li + 1, 0, lk
                n_line += 1
            k += 1
            w["n"] = n_line
            conf = CONF_SUPPORTED if sup[i] else CONF_UNSUPPORTED
            rows.append(f"5\t1\t{bi}\t{para_of[i] + 1}\t{li}\t{k}\t{w['x']}\t{w['y']}\t{w['w']}\t{w['h']}\t{conf}\t{w['text']}")
        hints += word_hints(b, words, sig)
        if b["b"].get("edge_unique"):
            sig["edge_kept"] += 1
            hints.append(f"# check L{first_line:03d}: page-edge text no other page repeats (a title or a running "
                         f"head?): '{' '.join(toks)[:50]}'")
    tsv = "\n".join(rows) + "\n"
    (d / "ocr" / f"{fm:04d}.tsv").write_text(tsv, encoding="utf-8")
    (d / "regions").mkdir(exist_ok=True)
    (d / "regions" / f"{fm:04d}.json").write_text(json.dumps(regions), encoding="utf-8")
    # page-level: words BOTH OCR engines read with confidence that are nowhere in the draft = dropped text
    have = bag([{"text": t} for b in out_blocks for t in b["toks"]] +
               [w for e in extra for line in e["lines"] for w in line])
    wkeys = bag(wit)
    # inside a VL word counts too: a drop cap leaves OCR 'fter' / 'andscapes', a glued dash 'man-made—'
    joined = "".join(key(t) for b in out_blocks for t in b["toks"])
    gone = [w["text"] for i, w in enumerate(body) if w["conf"] >= 85 and len(key(w["text"])) >= 4
            and key(w["text"]).isalpha() and key(w["text"]) in wkeys and key(w["text"]) not in have
            and key(w["text"]) not in joined
            and not w["text"].endswith("-") and not (i and body[i - 1]["text"].endswith("-"))]
    if gone:
        hints.append(f"# check page: words both OCR engines read are not in the draft: {', '.join(gone[:8])}"
                     f"{' ...' if len(gone) > 8 else ''} (dropped text? add it with A if printed)")
    sig["dropped_words"] = len(gone)
    # printed lines only the witness read (text over a photo, e.g. a credit on a full-page picture that VL leaves
    # empty and region OCR never reads): confident lines of real words that are nowhere in the draft
    wp = d / "witness" / f"{fm:04d}.json"
    if wp.exists():
        from .vocabulary import english_word
        draft_keys = joined + "".join(key(w["text"]) for e in extra for line in e["lines"] for w in line)
        only = []
        for ln in json.loads(wp.read_text(encoding="utf-8"))["lines"]:
            ks = [key(t) for t in ln["text"].split() if key(t).isalpha() and len(key(t)) >= 3]
            lk = edge_key(ln["text"])
            if len(lk) >= 8 and any(lk in t for t in HEAD_TITLES):
                continue                               # a running head / chapter tab: the TOC or book title
            if ln["score"] >= 0.97 and len(ks) >= 2 and sum(english_word(k) for k in ks) >= 0.6 * len(ks) \
                    and sum(k in draft_keys for k in ks) <= 0.3 * len(ks):
                only.append(ln["text"])
        if only:
            sig["witness_only"] = len(only)
            hints.append(f"# check page: printed text only the 2nd OCR read (over a picture?): "
                         f"{' | '.join(only[:4])[:120]} (add it with A if it is printed book text; photo text: ignore)")
    oh = order_hint(out_blocks)
    if oh:
        sig["order"] = 1
        hints.append(oh)
    if tess_failed:                                    # VL's draft, but the page still goes to a reviewer
        rec["fallback"], rec["draft_src"] = tess_failed, "vl"
        hints.insert(0, f"# check page: Tesseract read only {n_tess} words here, the VL reader {n_vl}: check every "
                        f"line against the image (text inside pictures is not book text)")
    rec["hints"], rec["signals"] = hints, sig
    return rec


def draft_source(rec) -> str:
    """Which reader the page's draft comes from: 'vl', 'witness' (PP-OCRv6) or 'tesseract'."""
    return rec.get("draft_src") or ("tesseract" if rec.get("fallback") else "vl")


def word_hints(b: dict, words: list, sig: dict) -> list:
    """`# check` lines for VL words neither OCR read, with what each engine read there."""
    out = []
    toks, sup = b["toks"], b["sup"]
    src, wsrc = b["src"], b["wsrc"]

    def alt(engine, i):
        """What `engine` read where token i sits (aligned run around it)."""
        sm = difflib.SequenceMatcher(None, [key(t) for t in toks], [key(w["text"]) for w in engine], autojunk=False)
        for op, i1, i2, j1, j2 in sm.get_opcodes():
            if i1 <= i < i2 and op == "replace":
                return " ".join(w["text"] for w in engine[j1:j2])[:40]
        return None

    i = 0
    while i < len(toks):
        if sup[i]:
            i += 1
            continue
        j = i
        while j + 1 < len(toks) and not sup[j + 1] and words[j + 1]["n"] == words[i]["n"]:
            j += 1
        span = " ".join(toks[i:j + 1])
        a, w2 = alt(src, i), alt(wsrc, i)
        if a or w2:
            sig["disagree"] += 1
            got = "; ".join(x for x in (f"Tesseract: '{a}'" if a else "", f"2nd OCR: '{w2}'" if w2 else "") if x)
            out.append(f"# check L{words[i]['n']:03d}: '{span}' ({got})")
        else:
            sig["unsupported"] += 1
            out.append(f"# check L{words[i]['n']:03d}: '{span}' read by VL only, no OCR read it: look at the image")
        i = j + 1
    # long OCR runs inside this box that VL lacks (a skipped line or table row)
    if src:
        sm = difflib.SequenceMatcher(None, [key(t) for t in toks], [key(w["text"]) for w in src], autojunk=False)
        for op, i1, i2, j1, j2 in sm.get_opcodes():
            run = [w for w in src[j1:j2] if w["conf"] >= 80 and len(key(w["text"])) >= 3]
            if op in ("delete", "insert", "replace") and j2 - j1 >= max(4, 2 * (i2 - i1) + 3) and len(run) >= 3:
                sig["dropped_runs"] += 1
                at = words[min(i1, len(words) - 1)]["n"] if words else 0
                out.append(f"# check L{at:03d}: OCR reads '{' '.join(w['text'] for w in src[j1:j2])[:60]}' here, "
                           f"VL has no such words (dropped text?)")
    return out


def table_lines(b: dict, lh: float, sup: list, rows: list, bi: int, n_line: int, hints: list):
    """A VL table: one draft line per row, cells laid out in columns so TA builds VL's grid."""
    trows = b["b"]["rows"]
    ncol = max(len(r) for r in trows)
    x0, y0, x1, y1 = b["bbox"]
    h = 10
    gap = 4 * h
    widths = [max((len(r[c]) if c < len(r) else 0) for r in trows) for c in range(ncol)]
    cw = max(2.0, min(0.5 * h, ((x1 - x0) - gap * (ncol - 1)) / max(1, sum(widths))))
    starts, x = [], x0
    for wd in widths:
        starts.append(x)
        x += wd * cw + gap
    step = max(3 * h, (y1 - y0) / max(1, len(trows)))
    ti = 0
    for ri, r in enumerate(trows):
        if not any(c.split() for c in r):
            continue                                   # an empty row writes no line
        n_line += 1
        k, y = 0, int(y0 + ri * step)
        for c, cell in enumerate(r):
            pos = 0
            for t in cell.split():
                k += 1
                s = sup[ti] if ti < len(sup) else False
                ti += 1
                xw = int(starts[c] + pos * cw)
                pos += len(t) + 1
                rows.append(f"5\t1\t{bi}\t1\t{ri + 1}\t{k}\t{xw}\t{y}\t{max(1, int(len(t) * cw))}\t{h}\t"
                            f"{CONF_SUPPORTED if s else CONF_UNSUPPORTED}\t{t}")
                if not s and key(t):
                    hints.append(f"# check L{n_line:03d}: table cell word '{t}' read by VL only: look at the image")
    return trows, n_line


def witness_tsv(slug: str, fm: int, regions: list):
    """PP-OCRv6's lines as a Tesseract-format TSV, placed in Tesseract's layout regions (whose order is the
    reading order: columns stay columns). On real reader loops (index pages) PP-OCRv6 matches the finished
    page's words at 0.97-1.00 against Tesseract's ~0.5, so a Tesseract draft there means retyping most of the
    page. Returns (tsv text, regions) or None."""
    wp = book_dir(slug) / "witness" / f"{fm:04d}.json"
    if not wp.exists():
        return None
    lines = [ln for ln in json.loads(wp.read_text(encoding="utf-8"))["lines"] if ln["text"].strip()]
    if not lines:
        return None
    regs = [r for r in regions if r.get("bbox")]

    def area(b):
        return (b[2] - b[0]) * (b[3] - b[1])

    groups, extra = {}, []
    for ln in lines:
        x0, y0, x1, y1 = ln["box"]
        cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
        inside = [r for r in regs if r["bbox"][0] <= cx <= r["bbox"][2] and r["bbox"][1] <= cy <= r["bbox"][3]]
        if inside:                                     # the largest region: a column, not a recovered line in it
            groups.setdefault(max(inside, key=lambda r: area(r["bbox"]))["block"], []).append(ln)
        else:
            extra.append(ln)
    regions = [dict(r) for r in regions]
    if extra:                                          # text outside every region: one more block at the end
        nb = max([r["block"] for r in regions] + [0]) + 1
        bx = [ln["box"] for ln in extra]
        regions.append({"block": nb, "label": "recovered", "bbox": [min(b[0] for b in bx), min(b[1] for b in bx),
                                                                     max(b[2] for b in bx), max(b[3] for b in bx)]})
        groups[nb] = extra
    rows_out, wn = [HEADER, VL_MARK], 0
    for blk in sorted(groups):
        lns = sorted(groups[blk], key=lambda l: (l["box"][1] + l["box"][3]) / 2)
        printed = []                                   # lines on one printed row ('Mixed grill' + '312') joined
        for ln in lns:
            cy, h = (ln["box"][1] + ln["box"][3]) / 2, ln["box"][3] - ln["box"][1]
            if printed and abs(cy - printed[-1]["cy"]) <= 0.5 * min(h, printed[-1]["h"]):
                printed[-1]["lines"].append(ln)
            else:
                printed.append({"cy": cy, "h": h, "lines": [ln]})
        hs = sorted(p["h"] for p in printed)
        mh = hs[len(hs) // 2] if hs else 20
        par, line_no, prev_bottom = 1, 0, None
        for p in printed:
            top = min(l["box"][1] for l in p["lines"])
            if prev_bottom is not None and top - prev_bottom > 0.9 * mh:
                par, line_no = par + 1, 0
            line_no += 1
            prev_bottom = max(l["box"][3] for l in p["lines"])
            for ln in sorted(p["lines"], key=lambda l: l["box"][0]):
                x0, y0, x1, y1 = ln["box"]
                text = ln["text"].strip()
                per, pos = (x1 - x0) / max(1, len(text)), 0
                for tok in text.split():
                    at = text.index(tok, pos)
                    pos = at + len(tok)
                    wn += 1
                    rows_out.append(f"5\t1\t{blk}\t{par}\t{line_no}\t{wn}\t{int(x0 + at * per)}\t{int(y0)}\t"
                                    f"{max(1, int(len(tok) * per))}\t{int(y1 - y0)}\t{round(100 * ln['score'], 1)}\t{tok}")
    return "\n".join(rows_out) + "\n", regions


def fallback(slug: str, fm: int, rec: dict, sig: dict, why: str, witness: bool = False) -> dict:
    """The draft for a page VL could not read: PP-OCRv6's lines in Tesseract's regions when VL looped
    (`witness`), else Tesseract's region OCR."""
    d = book_dir(slug)
    tess_p, treg_p = tess_files(slug, fm)
    built = witness_tsv(slug, fm, json.loads(treg_p.read_text(encoding="utf-8")) if treg_p.exists() else []) \
        if witness else None
    if built:
        (d / "ocr" / f"{fm:04d}.tsv").write_text(built[0], encoding="utf-8")
        (d / "regions").mkdir(exist_ok=True)
        (d / "regions" / f"{fm:04d}.json").write_text(json.dumps(built[1]), encoding="utf-8")
        rec.update(fallback=why, draft_src="witness", signals=sig)
        rec["hints"] = [f"# check page: VL reader not used on this page ({why}): PP-OCRv6 draft in the layout "
                        f"regions, check every line (reading order, missing or extra text)"]
        return rec
    if tess_p.exists():
        rows = tess_p.read_text(encoding="utf-8").splitlines()
        (d / "ocr" / f"{fm:04d}.tsv").write_text("\n".join(rows[:1] + [VL_MARK] + rows[1:]) + "\n", encoding="utf-8")
        if treg_p.exists():
            (d / "regions").mkdir(exist_ok=True)
            (d / "regions" / f"{fm:04d}.json").write_text(treg_p.read_text(encoding="utf-8"), encoding="utf-8")
    rec["fallback"] = why
    rec["signals"] = sig
    rec["hints"] = [f"# check page: VL reader not used on this page ({why}): Tesseract draft, check every line"]
    return rec


def check_record(slug: str, fm: int):
    p = book_dir(slug) / "vlcheck" / f"{fm:04d}.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


def run(slug: str, pages=None) -> list:
    d = book_dir(slug)
    pages = pages or manifest(slug)["pages"]
    (d / "vlcheck").mkdir(exist_ok=True)
    edge_pages = {}                                    # running heads: edge text repeated on other pages
    words = Counter()
    for fm in manifest(slug)["pages"]:
        vp = d / "vl" / f"{fm:04d}.json"
        if not vp.exists():
            continue
        data = json.loads(vp.read_text(encoding="utf-8"))
        words.update(key(t) for b in vl_blocks(data) for p in b["paras"] for t in p.split())
        ks = {edge_key(b.get("block_content") or "") for b in data["parsing_res_list"]
              if b["block_label"] in EDGE_LABELS | {"aside_text"} or side_tab(b, data["width"])}
        for k in ks:
            edge_pages[k] = edge_pages.get(k, 0) + 1
    BOOK_WORDS.clear()
    BOOK_WORDS.update(w for w, n in words.items() if n >= 2)
    HEAD_TITLES.clear()
    HEAD_TITLES.update(head_titles(slug))
    out = []
    for fm in pages:
        rec = build_page(slug, fm, edge_pages)
        (d / "vlcheck" / f"{fm:04d}.json").write_text(json.dumps(rec, ensure_ascii=False, indent=0), encoding="utf-8")
        out.append(rec)
    return out
