"""Page-level checks on ONE rendered page (work/<book>/md/NNNN.md), in plain words with the fix.

A reviewer writes edit commands but does not see what code makes of them: index entries kept as headings, a
heading that differs from the TOC wording, a chapter label as its own heading or a printed `*` mark that breaks
the Markdown would otherwise show only at the book build. These checks run where the pages are open: on a
reviewer's own pages right after it wrote them, and again on what is still open after the review.

Reads the TOC annotations in ann/; tasks/seen.json records the reasons already shown per page.
Every check mirrors a build gate. Each message starts with its CLASS.
"""
import re
from pathlib import Path

from .workspace import book_dir

SYM_OF = {"s1": "*", "s2": "†", "s3": "‡", "s4": "§", "s5": "**", "s6": "***", "s7": "****"}
INDEX_RUN_RE = re.compile(r"\d[,.]?\s+(?!See\b)[A-Z][a-z]")           # the gate's index_merged test
FRONT_BACK = {"index", "contents", "table of contents", "acknowledgments", "acknowledgements", "dedication",
              "preface", "foreword", "introduction", "glossary", "bibliography", "notes", "resources",
              "about the author", "about the authors", "credits", "copyright"}


def toc_rows(slug: str) -> list:
    """The printed TOC rows from the setup step's TOC annotations: [{level, title, page}]."""
    rows = []
    for f in sorted((book_dir(slug) / "ann").glob("*.txt")):
        txt = f.read_text(encoding="utf-8")
        if "\nTOC\n" in txt:
            rows += [{"level": int(a), "title": t.strip(), "page": pg.strip()} for a, t, pg in
                     re.findall(r"^\|\s*(\d)\s*\|(.+?)\|([^|]*)\|\s*$", txt, re.M)]
    return rows


def index_like(body: list) -> bool:
    """A page of index entries: many short plain lines, most ending in a page number (a chapter opener's
    'In this section' list or a table of dates is not one)."""
    plain = [ln for ln in body if ln.strip() and not ln.startswith(("#", "|", ">", "**"))]
    if len(plain) < 25 or sum(len(ln) for ln in plain) > 70 * len(plain):
        return False
    comma = sum(bool(re.search(r",\s*\d{1,3}(?:[-–]\d{1,3})?\s*$", ln)) for ln in plain)   # 'annual, 49, 105'
    ends = sum(bool(re.search(r"[A-Za-z.)]\s+\d{1,3}\s*$", ln)) for ln in plain)          # 'Abelia spp. 77'
    return comma >= 0.3 * len(plain) or ends >= 0.6 * len(plain)


def scan_page(slug: str, fm: int, raw: str, toc: list) -> list:
    """Problems of one rendered page, each '<CLASS>: what is wrong + how to fix it'."""
    from .assemble import norm, title_score
    from .scan import INDEX_HEAD_RE, scan_text
    if "@@TOC" in raw or "@@EMPTY" in raw:
        return []
    out = []
    m = re.search(r"^@@PAGE (\S+)", raw, re.M)
    page = m.group(1) if m else "none"
    body = [ln for ln in raw.splitlines() if not ln.startswith("@@")]
    heads = [(len(h), t.strip()) for h, t in re.findall(r"^(#{1,6}) (.+?)\s*$", "\n".join(body), re.M)]
    is_index = index_like(body)

    def in_toc(t):
        return any(title_score(t, r["title"]) >= 90 for r in toc)

    # 1. index: entries are never headings, entries never run together (gates index_merged, mid_split)
    if is_index:
        bad = [t for lv, t in heads if lv >= 3 and len(re.sub(r"[^A-Za-z]", "", t)) > 3 and not in_toc(t)
               and not INDEX_HEAD_RE.match("## " + t) and norm(t) not in FRONT_BACK]
        if bad:
            out.append("INDEX HEADING: index entries are never headings: remove the H on "
                       + ", ".join(repr(b) for b in bad[:6]) + (" ..." if len(bad) > 6 else "")
                       + " (plain entry lines; only letter dividers 'A', 'B' are K)")
        run = [ln for ln in body if not ln.startswith(("#", "|", ">", "- ", "[")) and len(INDEX_RUN_RE.findall(ln)) >= 2]
        if len(run) >= 3:
            out.append(f"INDEX MERGED: {len(run)} line(s) hold several index entries (e.g. '{run[0][:50]}'): one "
                       f"entry per line (P on the line where an entry starts); if the draft mixes the columns in "
                       f"one line and M cannot fix it, write FLAG with the reason")
    # 2. a bare chapter label kept as its own heading under the heading that carries it
    for lv, t in heads:
        if re.fullmatch(r"(chapter|part|appendix)\s+\w+", norm(t)) and \
                any(t2 != t and norm(t2).startswith(norm(t) + " ") for _, t2 in heads):
            out.append(f"HEADING: '{t}' is only the label of the heading that already carries it: drop that line (D)")
    # 3. the TOC chain: a row printed for this page needs its heading here, in the row's wording
    if toc and page not in ("none", ""):
        open_rows = [r for r in toc if r["page"] == page and not any(title_score(t, r["title"]) >= 90 for _, t in heads)]
        stray = [t for lv, t in heads if lv <= 2 and not in_toc(t)]
        for r in open_rows[:3]:
            lvl = min(4, r["level"] + 1)
            if stray and r["level"] <= 1:
                out.append(f"TOC: the contents list '{r['title']}' for this page ({page}) but the top heading here is "
                           f"'{stray[0]}', which is no TOC title. A TOC entry's heading takes the TOC wording even "
                           f"when the page prints it differently: `H{lvl} <its lines> = {r['title']}` (never FLAG "
                           f"this; name the difference in your reply)")
            else:
                out.append(f"TOC: the contents list '{r['title']}' for this page ({page}) but no heading here has "
                           f"that wording. If the title is printed on this page: `H{lvl} <its lines> = {r['title']}`; "
                           f"if that section starts on another page, change nothing")
        # a top-level heading inside the body that the TOC does not know takes a chapter ID away (gate chapter_id)
        nums = [int(r["page"]) for r in toc if r["page"].isdigit()]
        if page.isdigit() and nums and min(nums) < int(page) < max(nums) and not open_rows:
            for t in [t for lv, t in heads if lv == 2 and not in_toc(t) and norm(t) not in FRONT_BACK]:
                out.append(f"TOC: '## {t}' is a chapter-level heading but no TOC entry: inside the body such a "
                           f"title is H3 (keep H2 only if it really is its own chapter-level section)")
    # 4. the build gates, on this page (scan.py)
    text = "\n".join(body)
    s = scan_text(text)
    for ln in s.get("broken_bold", [])[:3]:
        out.append(f"BOLD: the line '{ln[:50]}' renders with an odd number of `**`. A printed asterisk mark at a "
                   f"line start is not bold: a footnote mark becomes `[^*]` / `[^**]` with its note line in N; a "
                   f"whole-line label is K on the line; else fix the line with R")
    if not is_index:
        for sp in s.get("mid_split", [])[:3]:
            out.append(f"SPLIT: a paragraph breaks mid-sentence at '{sp}': join with J on the second line, or M "
                       f"if another block sits between the two halves")
    for j in s.get("junk_glyph", [])[:3]:
        out.append(f"JUNK: stray glyph in '{j.strip()[:40]}': OCR noise is deleted (`F n: x ->` or D); a printed "
                   f"sign is fixed to what the page prints")
    for b in s.get("bullet_junk", [])[:3]:
        out.append(f"JUNK: the list item '{b.strip()[:40]}' still starts with a misread bullet: `F n: <glyph> ->`")
    for st in s.get("step_order", [])[:1]:
        out.append(f"STEPS: step numbers out of order ({st.split(': ', 1)[-1]}): put the steps in printed order with M")
    for h in s.get("hyphen_digit", [])[:2]:
        out.append(f"STEPS: a step numeral sits inside a broken word ('{h}'): move the numeral's line with M")
    for c in s.get("ai_caption", [])[:2]:
        out.append(f"CAPTION: '{c[:50]}' reads like a picture description, not printed text: D unless the page prints it")
    # 5. symbol footnotes are per page: every mark has its note line and every note its mark
    refs = {SYM_OF.get(x, x) for x in re.findall(r"\[\^([^\]\s]+)\](?!:)", text)}
    defs = {SYM_OF.get(x, x) for x in re.findall(r"^\[\^([^\]\s]+)\]:", text, re.M)}
    sym = lambda xs: sorted(x for x in xs if not x.isdigit())                      # noqa: E731
    for x in sym(refs - defs):
        out.append(f"NOTE: the mark [^{x}] has no note line on this page: put the line that starts with '{x}' in N "
                   f"(if the page prints no such note, the mark is not a footnote: undo the F)")
    for x in sym(defs - refs):
        out.append(f"NOTE: the note '{x} ...' has no mark in the text or table: write `[^{x}]` where the page prints "
                   f"the mark (`F n: word{x} -> word[^{x}]`, also inside table cells)")
    # a table's asterisk note left as a plain line
    prev = ""
    for ln in body:
        if not ln.strip():
            continue
        if re.match(r"\*{1,4}\s?[A-Za-z]", ln) and not re.match(r"\*\*[^*]+\*\*", ln) and prev.startswith("|"):
            out.append("NOTE: a table's asterisk note is plain text: `N` on the note line and the mark in the cell "
                       "as printed (`F n: word* -> word[^*]`, `**` -> `[^**]`)")
            break
        prev = ln
    return out



def bare(msg: str) -> str:
    """A reason without its source tag ('VERIFY: x', 'verify: x', 'lint: x' -> 'x'): one key for one question."""
    return re.sub(r"^(VERIFY|verify|LINT|lint|FIX|agent):\s*", "", msg.strip())


def seen_path(slug: str) -> Path:
    return book_dir(slug) / "tasks" / "seen.json"


def load_seen(slug: str) -> dict:
    """{fm: [reason, ...]} every reason a reviewer has already been shown for a page (its own check, or a
    post-review task): such a reason never goes back again."""
    import json
    p = seen_path(slug)
    return {int(k): v for k, v in json.loads(p.read_text(encoding="utf-8")).items()} if p.exists() else {}


def mark_seen(slug: str, shown: dict):
    import json
    seen = load_seen(slug)
    for fm, msgs in shown.items():
        seen[fm] = sorted(set(seen.get(fm, [])) | {bare(m) for m in msgs})
    p = seen_path(slug)
    p.parent.mkdir(exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps({str(k): v for k, v in sorted(seen.items())}, indent=1, ensure_ascii=False),
                   encoding="utf-8")
    tmp.replace(p)
