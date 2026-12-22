"""Triage: code writes the annotation of every page that needs no review and flags the rest for a reviewer.

A page is annotated by code when the check record has no strong `# check` hint and the page has no hard element:
  @@PAGE   printed number: the reader's page-number block or the strip OCR, checked against the book-wide offset
  E        nothing printed
  D        running heads and feet the reader took for body text (the same edge line on 3+ pages)
  H2-H4    title blocks of the reader; levels from the printed TOC, else ### for a paragraph title
  J        a text block that continues the block before it (no closing punctuation, lowercase start)
Flagged: a strong hint, a table / drawing labels / OCR-only text / footnotes / side text, index pages, page
number doubts, a TOC entry printed for the page with no heading on it, and a ~5% random sample of the rest.
Weak reasons (WEAK_REASONS, weak_hint) are recorded but do not flag a page on their own.

`leafproof triage` writes ann/ (unflagged pages), ann_auto/ (code's proposal for flagged pages) and
tasks/triage.json.
"""
import json
import random
import re
from collections import Counter
from pathlib import Path

from .workspace import book_dir, manifest, page_height

FLAG_LABELS = {"table": "table", "figure_text": "drawing labels", "recovered": "OCR-only text",
               "footnote": "footnotes",
               # captions alone are not a reason: their words are checked like any text
               "aside_text": "side text", "chart": "chart", "formula": "formula", "display_formula": "formula",
               "algorithm": "algorithm", "seal": "seal", "header": "edge text kept", "footer": "edge text kept",
               "abstract": "abstract box", "reference": "references", "reference_content": "references"}
TITLE_LABELS = {"paragraph_title", "doc_title"}
SAMPLE = 0.05           # share of the unflagged pages: the only honest measure of what triage misses
SOFT_REASONS = ("side text",)                  # a layout reason a book may print on most pages
RECURRING = 0.10
# Reasons that never flag a page on their own. Pages flagged only for these needed a major change on 7-9% (front
# matter), 3-7% (abstract box) and 0% (edge text kept) of pages; randomly sampled unflagged pages on ~12%.
WEAK_REASONS = ("front matter up to the contents", "abstract box", "edge text kept")
FRACS = "¼½¾⅛⅜⅝⅞⅓⅔"
ROMAN_RE = re.compile(r"[ivxlc]{1,7}", re.I)
INDEX_LINE_RE = re.compile(r"\d{1,4}(?:[-–]\d{1,4})?[.,;]?\s*$")


def letters(s: str) -> str:
    return re.sub(r"[^a-z]", "", s.lower())


def roman_value(t: str) -> int:
    """Value of a lowercase roman folio ('xii' -> 12), 0 when the token is not one ('ill', 'civil', 'mix')."""
    vals = {"i": 1, "v": 5, "x": 10, "l": 50, "c": 100}
    if not re.fullmatch(r"[ivxlc]{1,7}", t):
        return 0
    n = sum(-vals[a] if vals[a] < vals[b] else vals[a] for a, b in zip(t, t[1:])) + vals[t[-1]]
    form = "".join(s * c for s, c in zip(("c", "xc", "l", "xl", "x", "ix", "v", "iv", "i"),
                                         _roman_counts(n)))
    return n if form == t else 0


def _roman_counts(n: int) -> list:
    out = []
    for v in (100, 90, 50, 40, 10, 9, 5, 4, 1):
        out.append(n // v)
        n %= v
    return out


def folio_tokens(text: str) -> tuple:
    """(edge text without its folio, folio tokens): a running head carries the page number before or after
    it ('xii The Example Book', 'LAWNS 181', '▶ 34 SPRING'). Folios are digits or lowercase roman."""
    toks, fol = text.split(), []
    def bare(t):
        return re.sub(r"^\W+|\W+$", "", t)
    while toks and bare(toks[0]) == "":                # ornaments: '▶'
        toks.pop(0)
    while toks and bare(toks[-1]) == "":
        toks.pop()
    # one folio at each end at most: 'Planting area: 32' x 12'' is not a head with the folios 12, x, 32
    if toks and (bare(toks[0]).isdigit() or roman_value(bare(toks[0]))):
        fol.append(toks.pop(0))
    if toks and (bare(toks[-1]).isdigit() or roman_value(bare(toks[-1]))):
        fol.append(toks.pop())
    return " ".join(toks), [bare(t) for t in fol]


def head_key(text: str) -> str:
    """Running-head identity without the folio ('xii The Example Book' = '2 The Example Book'; a roman folio
    would make each front-matter head unique). Inner digits stay: 'Time required: 30 minutes' and
    '... 45 minutes' are different lines (box labels)."""
    return re.sub(r"[^a-z0-9]", "", folio_tokens(text)[0].lower())


def toc_rows(slug: str) -> list:
    """Printed TOC rows from the TOC page annotations: {level, title, page, fm}."""
    from .annotations import parse_ann
    rows = []
    for f in sorted((book_dir(slug) / "ann").glob("*.txt")):
        a = parse_ann(f.read_text(encoding="utf-8"))
        for r in a["toc"]:
            cells = [c.strip() for c in r.strip("|").split("|")]
            if len(cells) >= 3 and cells[0].isdigit():
                rows.append({"level": int(cells[0]), "title": cells[1], "page": cells[2], "fm": int(f.stem)})
    return rows


def book_offsets(slug: str) -> list:
    """File-Marker minus printed page: the (up to 3) offsets the strip OCR votes for on 3+ pages."""
    from .verify import page_offsets
    p = book_dir(slug) / "cv.json"
    votes = page_offsets(json.loads(p.read_text(encoding="utf-8"))["pages"] if p.exists() else {})
    out = [o for o, n in votes.most_common(3) if n >= 3]
    # the reader's own folio blocks lead when they clearly agree: with rotated edge text the strip vote can
    # scatter over several offsets while every reader folio agrees, and the main offset sets code's Book Pages
    vl = Counter()
    for f in sorted((book_dir(slug) / "vl").glob("*.json")):
        for b in json.loads(f.read_text(encoding="utf-8")).get("parsing_res_list", []):
            s = b["block_content"].strip()
            if b["block_label"] == "number" and s.isascii() and s.isdigit():
                vl[int(f.stem) - int(s)] += 1
    if vl:
        o, n = vl.most_common(1)[0]
        if n >= 5 and n >= 0.6 * sum(vl.values()) and (not out or out[0] != o):
            out = [o] + [x for x in out if x != o][:2]
    return out


def page_numbers(slug: str, pages: list) -> dict:
    """fm -> (printed number or 'none', doubt or None). The reader gives the folio as a 'number' block, the
    Tesseract edge strips give candidates (cv.json), and the book-wide offset vote says what to expect."""
    d = book_dir(slug)
    cv = json.loads((d / "cv.json").read_text(encoding="utf-8"))["pages"] if (d / "cv.json").exists() else {}
    offsets = book_offsets(slug)
    out = {}
    for fm in pages:
        p = d / "vl" / f"{fm:04d}.json"
        nums = []
        if p.exists():
            data = json.loads(p.read_text(encoding="utf-8"))
            nums = [b["block_content"].strip() for b in data["parsing_res_list"] if b["block_label"] == "number"
                    and ((b["block_content"].strip().isascii() and b["block_content"].strip().isdigit())
                         or ROMAN_RE.fullmatch(b["block_content"].strip()))]  # a circled digit ('③') is no folio
        cands = set(cv.get(str(fm), {}).get("page_candidates", []))
        expect = [str(fm - o) for o in offsets if fm - o > 0]
        hit = [n for n in nums if n in expect]
        if hit:
            out[fm] = (hit[0], None)
        elif len(nums) == 1 and not nums[0].isdigit():
            out[fm] = (nums[0].lower(), None)             # roman front-matter folio
        elif nums:
            out[fm] = (nums[0], f"page number {nums[0]} does not follow the book's numbering (expected "
                                f"{'/'.join(expect) or '?'})")
        elif any(e in cands for e in expect[:1]):
            out[fm] = (expect[0], None)                    # the reader saw no folio block, the strip OCR read it
        # only the main offset: a stray offset from cross-reference footers ('Apple Cake, page 116') would make
        # a reference the page number
        elif edge := edge_folios(p, expect[:1]):
            out[fm] = (edge, None)
        else:
            out[fm] = ("none", None)
    return out


def edge_folios(vl_json: Path, expect: list):
    """A folio inside a running-head block at the top or bottom edge ('34 SPRING' as a header, 'xii The
    Example Book' as a title): digits only when they are the number the book's offset expects; a lowercase roman
    folio only before or after running-head words."""
    if not vl_json.exists():
        return None
    data = json.loads(vl_json.read_text(encoding="utf-8"))
    H = data["height"]
    for b in data["parsing_res_list"]:
        y0, y1 = b["block_bbox"][1], b["block_bbox"][3]
        if 0.12 * H < (y0 + y1) / 2 < 0.88 * H:
            continue
        rest, fol = folio_tokens(b.get("block_content") or "")
        if len(letters(rest)) < 4:
            continue
        for f in fol:
            if f in expect or (not f.isdigit() and roman_value(f)):
                return f
    return None


def running_heads(slug: str, pages: list, lines_of: dict) -> dict:
    """Edge lines (first or last two lines of the page, in the top or bottom 12%) repeated on 3+ pages of one run
    (gaps of at most 4 pages: a head sits on every page or every other page of its chapter). A box label that
    recurs here and there ('Tools & Materials') is book text.
    -> {head key: pages where that edge line carries no folio} (annotate: an encyclopedia entry's title)."""
    at, bare = {}, {}
    for fm in pages:
        ls = lines_of[fm]
        h = page_height(slug, fm)
        for l in ls[:2] + ls[-2:]:
            k = head_key(l["text"])
            if len(re.sub(r"[^a-z]", "", k)) >= 4 and "y" in l and not 0.12 < (l["y"] + l["y1"]) / 2 / h < 0.88:
                at.setdefault(k, set()).add(fm)
                if not folio_tokens(l["text"])[1]:
                    bare.setdefault(k, set()).add(fm)
    heads = {}
    for k, fms in at.items():
        fms, run = sorted(fms), 1
        for a, b in zip(fms, fms[1:]):
            run = run + 1 if b - a <= 4 else 1
            if run >= 3:
                heads[k] = bare.get(k, set())
                break
    return heads


def heading_level(text: str, label: str, toc: list, page: str = None):
    """(level, TOC title or None): a title that matches a printed TOC row takes that row's level + 1.
    Ties go to the row printed for this page, then to the closer text: 'Getting Started' on page 94 is the
    section row, not 'Chapter 5: Getting Started' (page 81), which scores the same once the prefix is stripped."""
    from rapidfuzz import fuzz

    from .assemble import norm, title_score
    best, row = (0,), None
    for r in toc:
        s = (title_score(text, r["title"]), r["page"] == page, fuzz.ratio(norm(text), norm(r["title"])))
        if s > best:
            best, row = s, r
    if row and best[0] >= 90:
        return min(4, row["level"] + 1), row["title"]
    # in a book with a TOC, a big title that no TOC row names is never a chapter (entry heads such as
    # 'BOTRYCHIUM, Grape fern' stay below the chapters)
    return (2 if label == "doc_title" and not toc else 3), None


def toc_starts_unmatched(ls: list, labels: dict, page: str, toc: list, heads=frozenset()) -> list:
    """TOC titles printed for this page that no title block on it matches. A chapter whose opening page prints
    no title (only the running head), or whose title the reader took for plain text, needs a reviewer."""
    pages = [page] if isinstance(page, str) else list(page)
    # roman front-matter pages too ('Notice' on page xiii)
    rows = [r for r in toc if r["page"] in pages and (r["page"].isdigit() or ROMAN_RE.fullmatch(r["page"].lower()))]
    def ok(l):                                         # a title line, not a running head
        return labels.get(l["block"], "text") in TITLE_LABELS and head_key(l["text"]) not in heads
    return [r["title"] for r in rows if not title_lines(ls, r["title"], ok, whole=True)]


def title_lines(ls: list, title: str, ok=lambda l: True, thr: float = 90, whole=False) -> list:
    """Line numbers of the line, or run of up to 3 consecutive lines, that print `title` (a TOC title can be set
    in two title boxes: 'Interview with a Head Chef' / 'Owner of ...'). whole: the run covers whole blocks (the
    last line 'FLOWERS' of the title 'GREAT SPRING FLOWERS' is not the TOC's 'Flowers')."""
    from .assemble import title_score
    for size in (1, 2, 3):
        for i in range(len(ls) - size + 1):
            run = ls[i:i + size]
            if whole and ((i and ls[i - 1]["block"] == run[0]["block"])
                          or (i + size < len(ls) and ls[i + size]["block"] == run[-1]["block"])):
                continue
            if all(ok(l) for l in run) and title_score(" ".join(l["text"] for l in run), title) >= thr:
                return [l["n"] for l in run]
    return []


LABEL_RE = re.compile(r"(chapter|ch\.?|part|appendix|section|lesson|unit)\s+\w+", re.I)


def label_before(ls: list, run: list, title: str, drop, labels: dict) -> list:
    """The chapter label printed in its own title box right above the title ('CHAPTER 1' over 'Introduction to
    Gardening', row 'Chapter 1: Introduction to Gardening'): part of the same heading, not a second one."""
    i = next((k for k, l in enumerate(ls) if l["n"] == run[0]), 0)
    if not i:
        return []
    p = ls[i - 1]
    lab = p["text"].strip()
    if p["n"] in drop or labels.get(p["block"], "text") not in TITLE_LABELS or not LABEL_RE.fullmatch(lab):
        return []
    return [p["n"]] if label_matches(lab, title) else []


def label_matches(lab: str, title: str) -> bool:
    """'CHAPTER 1' labels the title 'Chapter 1: Introduction ...' and, in a book whose TOC writes the number
    alone, '1 Start With a Plan ...'."""
    from .assemble import norm
    nl, t = norm(lab), norm(title)
    m = re.fullmatch(r"(chapter|ch) (\w+)", nl)
    return t.startswith(nl + " ") or bool(m and t.startswith(m.group(2) + " "))


def merge_labels(out: list, ls: list) -> list:
    """Final pass of a page's annotation: a lone label line ('CHAPTER 2') right above a titled heading it
    labels becomes part of that heading, never a heading of its own."""
    text = {l["n"]: l["text"].strip() for l in ls}
    order = [l["n"] for l in ls]
    heads = {}
    for i, a in enumerate(out):
        m = re.fullmatch(r"H(\d) ([\d,]+)(?: = (.*))?", a)
        if m:
            heads[i] = (m.group(1), [int(x) for x in m.group(2).split(",")], m.group(3))
    drop = set()
    for i, (lvl, nums, title) in heads.items():
        if not title or nums[0] not in order or not order.index(nums[0]):
            continue
        prev = order[order.index(nums[0]) - 1]
        j = next((k for k, (_, ns, t) in heads.items() if ns == [prev] and not t), None)
        if j is not None and LABEL_RE.fullmatch(text.get(prev, "")) and label_matches(text[prev], title):
            out[i] = f"H{lvl} {','.join(map(str, [prev] + nums))} = {title}"
            drop.add(j)
    return [a for k, a in enumerate(out) if k not in drop]


SUPD = "¹²³⁰⁴⁵⁶⁷⁸⁹"
NOTE_MARK_RE = re.compile(rf"([A-Za-z]+|[.,;:!?”\"’)\]])\s?([{SUPD}]{{1,3}})(?![\w{SUPD}])")
NOTE_LINE_RE = re.compile(rf"^\s*(\d{{1,3}}|[{SUPD}]{{1,3}})\.?\s+[A-Z“\"]")
UNITS = {"m", "cm", "mm", "km", "ft", "in", "yd", "sq", "sec", "s", "x"}


def note_marker(ls: list) -> bool:
    """A superscript digit right after a word or closing punctuation ('zero.” ¹ But', 'yourself³'): a footnote
    reference, which must become [^N]. Units are not notes ('m²', 'ft²')."""
    return bool(note_mark_fixes(ls))


def note_mark_fixes(ls: list) -> list:
    """(line, old, new) for every superscript note mark after a word: 'they¹' -> 'they[^1]', 'zero.” ¹' ->
    'zero.”[^1]'. The reader prints the mark as a superscript, so the answer is known (a bare '¹' is read as
    junk by the build); the note text (N) stays with the reviewer. Units are not notes ('m²', 'ft²')."""
    out = []
    for l in ls:
        for m in NOTE_MARK_RE.finditer(l["text"]):
            w = m.group(1)
            if w.isalpha() and (len(w) < 2 or w.lower() in UNITS):
                continue
            num = m.group(2).translate(str.maketrans(SUPD, "1230456789"))
            out.append((l["n"], m.group(0), f"{w}[^{num}]"))
    return out


def note_lines(ls: list, h: int) -> bool:
    """Small numbered lines in the bottom quarter ('1. Jane Doe and John Roe, ...'), or numbered lines under a
    'NOTES' heading anywhere on the page (chapter-end notes): footnote text. Alone it also fires on numbered
    steps and lists, so triage uses it only in a book that has note markers."""
    hs = [l["y1"] - l["y"] for l in ls if "y" in l]
    if not hs:
        return False
    lh = sorted(hs)[len(hs) // 2]
    notes_head = next((i for i, l in enumerate(ls) if re.fullmatch(r"(end)?notes?", letters(l["text"]))), None)
    return any(NOTE_LINE_RE.match(l["text"]) and ((notes_head is not None and i > notes_head)
                                                   or (l["y"] > 0.75 * h and l["y1"] - l["y"] < 0.9 * lh))
               for i, l in enumerate(ls) if "y" in l)


def is_index_page(ls: list) -> bool:
    texts = [l["text"] for l in ls if len(l["text"]) > 2]
    return len(texts) >= 15 and sum(bool(INDEX_LINE_RE.search(t)) for t in texts) >= 0.4 * len(texts)


def annotate(slug: str, fm: int, ls: list, labels: dict, page: str, heads: set, toc: list, toc_missing=(),
             at=None, index=False, fixes=()) -> list:
    """The annotation lines of one unflagged page (or code's proposal for a flagged one). toc_missing: TOC
    titles that start on this page with no title block (toc_starts_unmatched), proposed as a heading on the
    line that carries the title, else inserted at the top (`H2 0 = <title>`). at: the page's printed number,
    or the one the book's main offset implies on a folio-less page. fixes: sure word fixes (hb_fix)."""
    at = at or [page]
    from .draft import draft_hash
    h = page_height(slug, fm)
    out = [f"# draft:{draft_hash(ls)}", "# auto: written by `leafproof triage` (page needs no review)",
           f"@@PAGE {page}"]
    if not ls:
        return out + ["E"]
    # running heads: repeated edge lines, or an edge line that carries this page's own folio ('234 / APPENDIX B'
    # on page 234: the head of a one-page appendix repeats nowhere). An encyclopedia entry's title has the words
    # of the running head that follows it ('Cold Frames', heads 'COLD FRAMES 131'): a title block that prints a
    # TOC entry and is the only folio-less copy of that head in the book stays, or its TOC link loses its target.
    # A head the reader gives without a folio on every page still goes.
    from .assemble import title_score

    def toc_title(l):
        k = head_key(l["text"])
        return (labels.get(l["block"], "text") in TITLE_LABELS and not folio_tokens(l["text"])[1]
                and isinstance(heads, dict) and heads.get(k) == {fm}
                and any(title_score(l["text"], r["title"]) >= 90 for r in toc))
    drop = [l["n"] for l in ls if not 0.12 < (l["y"] + l["y1"]) / 2 / h < 0.88
            and (head_key(l["text"]) in heads
                 or (page != "none" and page in folio_tokens(l["text"])[1]
                     and len(letters(folio_tokens(l["text"])[0])) >= 4))
            and not toc_title(l)]
    if drop:
        out.append("D " + ",".join(map(str, drop)))
    used = set()
    block_of = {l["n"]: l["block"] for l in ls}
    for r in toc:                                      # a TOC title split over 2-3 title boxes: one heading
        # (also on a folio-less opener: 'Appendix' / 'Blank Forms' is one heading)
        if r["page"] in at and r["title"] not in toc_missing:
            run = title_lines(ls, r["title"], lambda l: l["n"] not in drop
                              and labels.get(l["block"], "text") in TITLE_LABELS, whole=True)
            if run:
                run = label_before(ls, run, r["title"], drop, labels) + run
            if len(run) > 1:
                out.append(f"H{min(4, r['level'] + 1)} {','.join(map(str, run))} = {r['title']}")
                used |= {block_of[n] for n in run}
    top = False
    for t in toc_missing:
        row = next(r for r in toc if r["title"] == t)
        run = title_lines(ls, t, lambda l: l["n"] not in drop, 85, whole=True)
        lvl = min(4, row['level'] + 1)
        if not run and top:     # a 2nd heading at line 0 would replace the 1st (render keys H by line)
            out.append(f"A 0 = {'#' * lvl} {t}")
            continue
        top = top or not run
        out.append(f"H{lvl} {','.join(map(str, run)) or 0} = {t}")
        used |= {block_of[n] for n in run}
    blocks = {}
    for l in ls:
        if l["n"] not in drop:
            blocks.setdefault(l["block"], []).append(l)
    # a short label title box right above its title ('INTRODUCTION' / 'My Story') whose joined words are a TOC
    # row ('Introduction: My Story'): one heading in the TOC wording. This also covers a TOC without page
    # numbers, where the row loop above places nothing
    order = [l["n"] for l in ls]
    tb = [(b, bl) for b, bl in blocks.items() if labels.get(b, "text") in TITLE_LABELS and b not in used]
    for (b1, l1), (b2, l2) in zip(tb, tb[1:]):
        if b1 in used or b2 in used or order.index(l2[0]["n"]) != order.index(l1[-1]["n"]) + 1:
            continue
        t1, t2 = " ".join(l["text"] for l in l1).strip(), " ".join(l["text"] for l in l2).strip()
        if len(t1.split()) > 3 or len(re.sub(r"[^A-Za-z]", "", t2)) < 3:     # a '.' or a '6' is no title
            continue
        row = next((r for r in toc if title_score(f"{t1}: {t2}", r["title"]) >= 95
                    and title_score(t2, r["title"]) < 90), None)
        if row:
            out.append(f"H{min(4, row['level'] + 1)} {','.join(str(l['n']) for l in l1 + l2)} = {row['title']}")
            used |= {b1, b2}
    prev = None
    for b, bl in blocks.items():
        lab = labels.get(b, "text")
        if b in used:
            prev = ("title", bl)
            continue
        if lab in TITLE_LABELS:
            text = " ".join(l["text"] for l in bl)
            level, title = heading_level(text, lab, toc, page)
            # on an index page the reader calls bold main entries titles ('Petunia', 'Pinus'): never headings;
            # only the letter dividers are bold labels
            if index and not title:
                if len(letters(text)) <= 3:
                    out.append("K " + ",".join(str(l["n"]) for l in bl))
                prev = (lab, bl)
                continue
            # a TOC title printed far from its row's page is a recap or overview copy, not the section start
            row = next((r for r in toc if r["title"] == title), None) if title else None
            if row and row["page"].isdigit() and at and all(p.isdigit() for p in at) \
                    and min(abs(int(row["page"]) - int(p)) for p in at) > 2:
                level, title = 3, None
            nums = ",".join(str(l["n"]) for l in bl)
            out.append(f"H{level} {nums}" + (f" = {title}" if title else ""))
        elif lab == "text" and prev and prev[0] == "text":
            last, first = prev[1][-1]["text"].rstrip(), bl[0]["text"].lstrip()
            if last and last[-1] not in ".!?:;\"”’)]" and first[:1].islower():
                out.append(f"J {bl[0]['n']}")
        prev = (lab, bl)
    text_of = {l["n"]: l["text"] for l in ls}
    for n, old, new in dict.fromkeys(fixes):           # the word must stand in that line; a dropped line needs none
        if n not in drop and old in text_of.get(n, ""):
            out.append(f"F {n}: {old} -> {new}")
    for n, old, new in note_mark_fixes(ls):            # superscript note marks -> [^N] (one F per mark)
        if n not in drop:
            out.append(f"F {n}: {old} -> {new}")
    return merge_labels(out, ls)


def wit_only_text(h: str) -> str:
    m = re.search(r"only the 2nd OCR read \(over a picture\?\): (.*?) \(add it with A", h)
    return m.group(1) if m else ""


def _english(w: str) -> bool:
    from .vocabulary import english_word
    w = re.sub(r"^[^A-Za-z]+|[^A-Za-z]+$", "", w)
    return bool(w) and english_word(w.lower())


WORD_HINT_RE = re.compile(r"# check L(\d+): '(\S+)' \(Tesseract: '(\S+)'(?:; 2nd OCR: '(\S*)')?\)$")


def hb_fix(h: str):
    """(line, the reader's word, Tesseract's word) when they differ only by b for h: 'bybrida' / 'hybrida',
    'Pblox' / 'Phlox', 'beirloom' / 'heirloom'. Both Paddle models take h for b in some italic caption fonts, and
    Tesseract's h has been the printed word every time, so code writes the fix itself. Not when both are English
    words and the second OCR does not back Tesseract ('book' / 'hook'): that needs a reviewer."""
    m = WORD_HINT_RE.match(h)
    if not m:
        return None
    n, x, t, w = int(m.group(1)), m.group(2), m.group(3), m.group(4)
    if len(x) != len(t) or x == t or not all(a == b or (a, b) in (("b", "h"), ("B", "H")) for a, b in zip(x, t)):
        return None
    if w != t and _english(x):
        return None
    return n, x, t


def weak_hint(h: str, wit_heads: dict, page_digits=frozenset()) -> bool:
    """A `# check` hint that does not send a page to review on its own (it stays in the draft: a reviewer who
    gets the page for another reason still settles it). Weak, as measured on reviewers' verdicts:
      - page-edge text no other page repeats: the reviewer kept the line (61%) or dropped it (36%), and no code
        signal tells the two apart;
      - text only the second OCR read that recurs on 3+ pages of the book without its folio: a running head over
        a picture, rightly left out by the reader. Unique text stays strong (a credit, a label over a photo);
      - 'OCR reads X here, VL has no such words': the reviewer did nothing at that line on 95% of 1,028 such
        hints. Strong only when X holds a number the page's draft has nowhere (a lost number is never small);
      - one word where only Tesseract disagrees, unless Tesseract's reading is an English word and the reader's
        is not: the reviewer kept the reader's word on 81-84% of these;
      - a b/h swap that code fixes itself (hb_fix).
    wit_heads: head key -> pages of the book with that witness-only text; page_digits: digit runs of the draft."""
    body = re.sub(r"^# check (L\d+|page):\s*", "", h)
    if "page-edge text no other page repeats" in body or hb_fix(h):
        return True
    if "only the 2nd OCR read" in body:
        k = head_key(wit_only_text(h))
        return len(letters(k)) >= 4 and wit_heads.get(k, 0) >= 3
    m = re.match(r"OCR reads '(.*)' here, VL has no such words", body)
    if m:
        return all(n in page_digits for n in re.findall(r"\d+", m.group(1)))
    m = re.match(r"'(\S+)' \(Tesseract: '(\S*)'\)$", body)
    if m and not re.search(rf"[\d{FRACS}]", m.group(1) + m.group(2)):
        return _english(m.group(1)) or not _english(m.group(2))
    return False


def triage(slug: str, write=True) -> dict:
    """Write ann/ for unflagged pages (pages that already have an annotation are left alone) and
    tasks/triage.json with every page's verdict and reasons. A page is flagged by a strong reason (or the
    random sample); `weak` lists the reasons that alone do not flag (WEAK_REASONS, weak_hint)."""
    from .draft import ocr_lines, region_labels
    from .vl_draft import check_record
    d = book_dir(slug)
    pages = manifest(slug)["pages"]
    have = {int(f.stem) for f in (d / "ann").glob("*.txt")} if (d / "ann").exists() else set()
    toc = toc_rows(slug)
    toc_end = max((r["fm"] for r in toc), default=0)
    idx_titles = [r for r in toc if re.match(r"index\b", r["title"].strip().lower())]
    lines_of = {fm: ocr_lines(slug, fm) for fm in pages}
    heads = running_heads(slug, pages, lines_of)
    nums = page_numbers(slug, pages)
    offsets = book_offsets(slug)
    markers = {fm for fm in pages if note_marker(lines_of[fm])}
    rng = random.Random(f"sample-{slug}")
    # a soft layout reason on more than RECURRING of the book's pages is the book's own recurring design: it is
    # not listed as a reason at all
    labels_of = {fm: region_labels(slug, fm) for fm in pages}
    soft_share = {r: sum(1 for fm in pages if any(FLAG_LABELS.get(x) == r for x in labels_of[fm].values()))
                  / max(1, len(pages)) for r in SOFT_REASONS}
    recurring = {r for r, share in soft_share.items() if share > RECURRING}
    recs = {fm: check_record(slug, fm) or {} for fm in pages}
    wit_heads = Counter(k for fm in pages for k in {head_key(wit_only_text(h)) for h in recs[fm].get("hints", [])
                                                    if "only the 2nd OCR read" in h})
    verdict = {}
    for fm in pages:
        why = []                                        # every reason, as the reviewer is told
        strong = False                                  # at least one of them earns the review
        if fm in have:
            verdict[fm] = {"flag": None, "why": ["annotation exists (TOC page or earlier run)"]}
            continue
        rec = recs[fm]
        if not rec:
            why.append("no VL check record")
        if rec.get("fallback"):
            why.append(f"VL fallback: {rec['fallback']}")
        hints = rec.get("hints", [])
        if hints:
            why.append(f"{len(hints)} check hint(s)")
        labels = labels_of[fm]
        for lab in sorted({FLAG_LABELS[x] for x in labels.values() if x in FLAG_LABELS}):
            if lab not in recurring:
                why.append(lab)
        # a contents page in the back half (a chapter overview) ends no front matter
        if fm <= toc_end and toc_end <= max(pages) / 2:
            why.append("front matter up to the contents")
        digits = frozenset(re.findall(r"\d+", " ".join(l["text"] for l in lines_of[fm])))
        strong = any(w not in WEAK_REASONS and "check hint" not in w for w in why) \
            or any(not weak_hint(h, wit_heads, digits) for h in hints)
        fixes = [f for h in hints if (f := hb_fix(h))]
        n_soft = len(why)                               # every reason added below is a strong one
        if is_index_page(lines_of[fm]) or (idx_titles and nums[fm][0].isdigit()
                                           and any(r["page"].isdigit() and int(nums[fm][0]) >= int(r["page"])
                                                   for r in idx_titles)):
            why.append("index page")
        if nums[fm][1]:
            why.append(nums[fm][1])
        # an unnumbered chapter opener (@@PAGE none) is checked against the page the book's offset implies (the
        # reader can misread a display title). Only the main offset: a weak one (a few stray votes) can place a
        # printed title on a cover or barcode page and propose a chapter heading there
        at = [nums[fm][0]] if nums[fm][0].isdigit() or ROMAN_RE.fullmatch(nums[fm][0]) \
            else [str(fm - o) for o in offsets[:1] if fm - o > 0]
        if any(re.search(r"\b0[a-z]{2,}", l["text"]) for l in lines_of[fm]):
            why.append("digit 0 read for the letter O")      # a drop cap all three readers take for 0 ('0ne')
        if fm in markers:
            why.append("footnote marker in the text (make it [^N])")
        elif markers and note_lines(lines_of[fm], page_height(slug, fm)):
            why.append("note lines at the page foot (N)")
        elif markers and any(r.startswith(("references", "note lines")) for r in verdict.get(fm - 1, {}).get("why", [])) \
                and sum(bool(re.match(r"\d{1,3}\.?\s+\S", l["text"])) for l in lines_of[fm]) * 2 >= len(lines_of[fm]) > 0:
            # the next page of book-end notes: numbered lines, no notes heading, plain text labels. Left
            # unflagged, its notes stay plain text and the chapters lose their markers
            why.append("note lines at the page foot (N)")
        missing = toc_starts_unmatched(lines_of[fm], labels, at, toc, heads)
        for t in missing:
            why.append(f"TOC entry starts here, no heading matches: {t[:40]!r}")
        strong = strong or len(why) > n_soft
        weak = [] if strong else why                    # reasons that did not flag the page: kept for reviewstats
        if not strong:
            why = ["random sample (~5%)"] if rng.random() < SAMPLE else []
        verdict[fm] = {"flag": bool(why), "why": why, **({"weak": weak} if weak else {})}
        if not why and write:
            ann = annotate(slug, fm, lines_of[fm], labels, nums[fm][0], heads, toc, at=at, fixes=fixes)
            (d / "ann").mkdir(exist_ok=True)
            (d / "ann" / f"{fm:04d}.txt").write_text("\n".join(ann) + "\n", encoding="utf-8")
        if why and write:                              # the reviewer starts from code's proposal
            ann = annotate(slug, fm, lines_of[fm], labels, nums[fm][0], heads, toc, missing, at=at,
                           index="index page" in why, fixes=fixes)
            (d / "ann_auto").mkdir(exist_ok=True)
            (d / "ann_auto" / f"{fm:04d}.txt").write_text("\n".join(ann) + "\n", encoding="utf-8")
    flagged = [fm for fm, v in verdict.items() if v["flag"]]
    auto = [fm for fm, v in verdict.items() if v["flag"] is False]
    if write:
        from .review import review_plan, small_views
        small_views(slug, flagged)
        review_plan(slug, {fm: verdict[fm]["why"] for fm in flagged})
    reasons = Counter(r.split(":")[0] if "hint" not in r else "check hints" for v in verdict.values()
                      if v["flag"] for r in v["why"])
    res = {"pages": len(pages), "flagged": flagged, "auto": auto, "reasons": dict(reasons.most_common()),
           "verdict": {str(k): v for k, v in verdict.items()}}
    if write:
        (d / "tasks").mkdir(exist_ok=True)
        (d / "tasks" / "triage.json").write_text(json.dumps(res, indent=1, ensure_ascii=False), encoding="utf-8")
    return res
