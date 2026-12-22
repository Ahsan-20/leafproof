"""Assemble one book from the per-page Markdown (work/<slug>/md/NNNN.md) into the finished files.

The pages come from OCR plus reviewer annotations. This module builds everything structural: page markers, Book
Page numbers, short heading IDs, the linked TOC, footnote IDs with page markers, markers above tables and
charts, YAML, the .txt twin, the .json sidecar and a report (`leafproof build`).

Inputs in work/<slug>/: manifest.json (from prep), md/NNNN.md (one file per rendered page) and meta.yaml
(Title, Author, Edition, Primary_Topics, tags). Outputs: <name>.md, .txt and .json in the output folder, and
work/<slug>/report.json.

Optional meta.yaml keys:
  book_page_overrides: {12: "vii"}     force a Book Page label for a File-Marker
  footnote_style: plain | scoped       plain = [^1], [^2] ... book-wide (default), scoped = [^ch3-4]
"""
import json
import re
from pathlib import Path

import yaml
from rapidfuzz import fuzz

from .workspace import book_dir, out_dir

PAGE_TAG_RE = re.compile(r"^@@PAGE\s+(\S+)\s*$")
HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$")
CH_HEAD_RE = re.compile(r"^#{1,2}\s+(chapter|part|appendix)\s+(\w+)\s*[:.]", re.I)
FN_DEF_RE = re.compile(r"^\[\^([^\]\s]+)\]:\s*(.*)$")
FN_REF_RE = re.compile(r"\[\^([^\]\s]+)\](?!:)")
ROMAN_RE = re.compile(r"^[ivxlcdm]+$", re.I)
CHART_RE = re.compile(r"^> \*\*(Chart|Diagram)\b")

SPECIAL_IDS = {
    "introduction": "introduction", "preface": "preface", "foreword": "foreword",
    "prologue": "prologue", "epilogue": "epilogue", "conclusion": "conclusion",
    "acknowledgments": "acknowledgments", "acknowledgements": "acknowledgments",
    "notes": "notes", "endnotes": "notes", "bibliography": "bibliography", "index": "index",
    "glossary": "glossary", "contents": "contents", "table of contents": "contents",
    "about the author": "about-author", "about the authors": "about-author",
    "resources": "resources", "references": "references", "dedication": "dedication",
    "afterword": "afterword", "selected bibliography": "bibliography",
}
WORDNUM = {w: i for i, w in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen "
    "fifteen sixteen seventeen eighteen nineteen twenty".split())}


def norm(s: str) -> str:
    s = s.lower().replace("’", "'").replace("“", '"').replace("”", '"')
    return re.sub(r"[^a-z0-9]+", " ", s).strip()


def num_of(token: str):
    token = token.lower()
    if token.isdigit():
        return int(token)
    return WORDNUM.get(token)


# ---------------------------------------------------------------- pages
def load_pages(root: Path, manifest: dict, flags: list):
    pages = []
    for fm in manifest["pages"]:
        p = root / "md" / f"{fm:04d}.md"
        if not p.exists():
            raise SystemExit(f"missing page file {p}")
        lines = p.read_text(encoding="utf-8").replace("\r\n", "\n").split("\n")
        m = PAGE_TAG_RE.match(lines[0].strip()) if lines else None
        if not m:
            raise SystemExit(f"{p}: line 1 is not an @@PAGE tag")
        printed = None if m.group(1).lower() == "none" else m.group(1)
        body = []
        for ln in lines[1:]:
            if ln.startswith("@@FLAG"):
                flags.append({"file_marker": fm, "flag": ln[6:].strip()})
            elif ln.startswith("@@NOTE"):
                continue                               # render log line (e.g. relocated fix), never book text
            else:
                body.append(ln)
        empty = any(ln.strip() == "@@EMPTY" for ln in body)
        pages.append({"fm": fm, "printed": printed, "lines": [] if empty else body, "empty": empty})
    return pages


def assign_book_pages(pages, overrides, report):
    """Book Page = printed number. Unnumbered pages inside the arabic run get the number implied by
    their numbered neighbours (when both agree); before it 'Frontmatter', after it 'Backmatter'."""
    arabic = [(p["fm"], int(p["printed"])) for p in pages if p["printed"] and p["printed"].isdigit()]
    offsets = [fm - n for fm, n in arabic]
    # flag printed numbers that disagree with both neighbours' offset (likely misread)
    for i, (fm, n) in enumerate(arabic):
        nb = [offsets[j] for j in (i - 1, i + 1) if 0 <= j < len(arabic)]
        if nb and all(o != fm - n for o in nb) and len(set(nb)) == 1:
            report["warnings"].append(f"File-Marker {fm}: printed page {n} breaks the sequence "
                                      f"(neighbours imply {fm - nb[0]})")
    first_ar = arabic[0][0] if arabic else None
    last_ar = arabic[-1][0] if arabic else None
    # unnumbered pages up to the last contents page are front matter, even when counting back from the first
    # printed number reaches them (a title or contents page is not "Book Page 1")
    toc_end = max((p["fm"] for p in pages if any(ln.strip() == "@@TOC" for ln in p["lines"])), default=0)
    for p in pages:
        fm = p["fm"]
        if str(fm) in overrides or fm in overrides:
            p["book_page"] = str(overrides.get(fm, overrides.get(str(fm))))
        elif p["printed"] and not (toc_end and fm > toc_end and ROMAN_RE.match(p["printed"])
                                   and not any(ROMAN_RE.match(q["printed"] or "") for q in pages
                                               if q is not p and abs(q["fm"] - fm) <= 3)):
            p["book_page"] = p["printed"].lower() if ROMAN_RE.match(p["printed"]) else p["printed"]
        elif p["printed"] and first_ar is None:
            # a lone roman 'folio' after the contents, none on the pages around it, is a reader's guess ('x' from
            # the line 'x + 2 = 0'), not a page number
            p["book_page"] = "Unnumbered"
            report["warnings"].append(f"File-Marker {fm}: lone roman page number '{p['printed']}' ignored")
        elif first_ar is not None and fm < first_ar and 1 <= fm - (arabic[0][0] - arabic[0][1]) < arabic[0][1] \
                and fm > toc_end:
            # unnumbered opening page(s) of the arabic run (e.g. Chapter 1 opener = page 1)
            p["book_page"] = str(fm - (arabic[0][0] - arabic[0][1]))
        elif first_ar is None and toc_end and fm > toc_end:
            # a book that prints no page numbers at all: its body is not front matter
            p["book_page"] = "Unnumbered"
        elif first_ar is None or fm < first_ar:
            p["book_page"] = "Frontmatter"
        elif fm > last_ar:
            p["book_page"] = "Backmatter"
        else:
            before = max((a for a in arabic if a[0] < fm), key=lambda a: a[0])
            after = min((a for a in arabic if a[0] > fm), key=lambda a: a[0])
            if before[0] - before[1] == after[0] - after[1]:
                p["book_page"] = str(fm - (before[0] - before[1]))
            else:
                p["book_page"] = "Unnumbered"
                report["warnings"].append(f"File-Marker {fm}: no printed number, neighbours disagree")


# ---------------------------------------------------------------- headings / ids
def short_slug(text: str, limit=20) -> str:
    """'Metric Equivalents' -> 'metric-equivalents' (whole words, <= limit chars)."""
    out = ""
    for w in norm(text).split():
        if len(out) + len(w) + (1 if out else 0) > limit:
            break
        out = f"{out}-{w}" if out else w
    return out or "sec"


class IdMaker:
    def __init__(self, numbered=False):
        # in a book whose chapters print "Chapter N", an unnumbered ## heading (Safety, Metric Equivalents,
        # Resource Guide) gets a title id, so it cannot take ch-1 from Chapter 1
        self.numbered = numbered
        self.used = set()
        self.ch_count = 0
        self.app_count = 0
        self.part_count = 0
        self.cur_top = None      # id of current ## heading
        self.cur_top_n = None    # chapter number if chapter
        self.sub = 0
        self.subsub = 0
        self.cur_sec = None

    def unique(self, base):
        i, cand = 1, base
        while cand in self.used:
            i += 1
            cand = f"{base}-{i}"
        self.used.add(cand)
        return cand

    def make(self, level, text, front=False, book_title=None):
        n = norm(text)
        # the book title repeated on the cover or title page is not a Part
        if level == 1 and book_title and n in (norm(book_title), norm(book_title.split(":")[0])):
            return self.unique("title"), None
        # ...nor are some of its words set apart on the cover ('the garden' / 'user's guide', or 'Flower Shop'
        # under 'Open & Manage a')
        if level == 1 and book_title and front and n and (norm(book_title).startswith(n + " ")
                                                                    or f" {n} " in f" {norm(book_title)} "):
            return self.unique("title"), None
        # an unnumbered ## heading before the contents page is front matter (a publisher's credits must not take
        # ch-1); also used after the last TOC entry (back matter)
        if level == 2 and front and not re.match(r"(chapter|ch|part|appendix|annex) \w+|\d+\b", n) \
                and n not in SPECIAL_IDS:
            hid = self.unique(short_slug(text))
            self.cur_top, self.cur_top_n = hid, None
            return hid, "other"
        if level == 1:
            m = re.match(r"part (\w+)", n)
            self.part_count += 1
            k = num_of(m.group(1)) if m and num_of(m.group(1)) else self.part_count
            return self.unique(f"part-{k}"), None
        if level == 2:
            self.sub = 0
            m = re.match(r"(appendix|annex) ([a-z0-9]+)\b", n)
            if m or n.startswith("appendix"):
                self.app_count += 1
                key = m.group(2) if m else str(self.app_count)
                hid = self.unique(f"app-{key}")
                self.cur_top, self.cur_top_n = hid, None
                return hid, "app"
            # every front or back matter name with a subtitle ("Glossary: Common Terms Explained") is special,
            # not the next chapter number
            lead = [k for k in SPECIAL_IDS if " " not in k]
            sp = n if n in SPECIAL_IDS else next((k for k in lead if re.match(re.escape(k) + r"\s*:", text.strip().lower())), None)
            if sp:      # "Introduction: Parts I and II" is the introduction, not chapter 1
                hid = self.unique(SPECIAL_IDS[sp])
                self.cur_top, self.cur_top_n = hid, None
                return hid, "special"
            m = re.match(r"(chapter|ch) (\w+)", n)
            k = num_of(m.group(2)) if m else None
            if k is None:
                # '50-Question Practice Exam' is no chapter 50, '90° Bends' no chapter 90 (every later topic id
                # would be doubled as ch-91-2 ...)
                m2 = None if re.match(r"\d+(?:[-–]\w|\s*[°%′″'\"])", text.strip()) \
                    else re.match(r"(\d+)\b", n)
                k = int(m2.group(1)) if m2 else None
            if k is None:      # 'One. The First Step'
                mw = re.match(r"\s*([A-Za-z]+)\.\s", text)
                k = num_of(mw.group(1)) if mw and num_of(mw.group(1)) else None
            if k is None and self.numbered:
                hid = self.unique(short_slug(text))
                self.cur_top, self.cur_top_n = hid, None
                return hid, "other"
            self.ch_count = k if k is not None else self.ch_count + 1
            hid = self.unique(f"ch-{self.ch_count}")
            self.cur_top, self.cur_top_n = hid, self.ch_count
            return hid, "chapter"
        # only numbered/lettered inserts ("Worksheet 3", "Table 2.1", "Sample A"), not "Table tent options"
        m = re.match(r"(worksheet|sample|checklist|exhibit|form|figure|table)\s+(\d[\w.]*|[a-z])\b", n)
        if level >= 3 and m:
            # numbered inserts don't consume section numbers: "3.2 Insurance" stays sec2-3-2
            pre = {"worksheet": "ws", "sample": "smp", "checklist": "chk", "exhibit": "exh",
                   "form": "form", "figure": "fig", "table": "tbl"}[m.group(1)]
            return self.unique(f"{pre}-{m.group(2)}"), None
        if level == 3:
            self.sub += 1
            self.subsub = 0
            base = f"sec{self.cur_top_n}-{self.sub}" if self.cur_top_n else f"{self.cur_top or 'sec'}-{self.sub}"
            base = self.fit(base)
            self.cur_sec = base
            return self.unique(base), None
        self.subsub += 1
        return self.unique(self.fit(f"{self.cur_sec or 'sub'}-{self.subsub}")), None

    def fit(self, hid):
        """An id over the short limit (24) under a long named heading ('instructions-to-the-2-1-1') takes
        the initials of its words ('itt-2-1-1'); ids that fit are never changed."""
        m = re.match(r"([a-z]+(?:-[a-z]+)*)((?:-\d+)+)$", hid)
        if len(hid) <= 24 or not m:
            return hid
        return "".join(w[0] for w in m.group(1).split("-")) + m.group(2)


# ---------------------------------------------------------------- toc
def parse_toc(pages):
    rows = []
    for p in pages:
        lines, keep, i = p["lines"], [], 0
        while i < len(lines):
            if lines[i].strip() == "@@TOC":
                i += 1
                while i < len(lines) and not lines[i].strip().startswith("|"):
                    i += 1
                hdr = True
                while i < len(lines) and lines[i].strip().startswith("|"):
                    cells = [c.strip() for c in lines[i].strip().strip("|").split("|")]
                    if hdr or set(lines[i].replace("|", "").strip()) <= set("-: "):
                        hdr = hdr and not set(lines[i].replace("|", "").strip()) <= set("-: ")
                        i += 1
                        continue
                    if len(cells) >= 3:
                        rows.append({"level": int(cells[0] or 1), "title": cells[1], "page": cells[2],
                                     "fm": p["fm"]})
                    i += 1
                if not any("@@TOC_HERE" in k for k in keep):
                    if not any(HEADING_RE.match(k) for k in keep) and not any(
                            r["fm"] < p["fm"] for r in rows):
                        keep.extend(["## Table of Contents", ""])
                    keep.append("@@TOC_HERE")
                continue
            keep.append(lines[i])
            i += 1
        p["lines"] = keep
    return rows


PREFIX_RE = re.compile(r"^(?:(?:chapter|ch|part|worksheet|sample|checklist|exercise|day|step|"
                       r"lesson|figure|table|form)\s+\w+\s*|recipe\s+\d+\s*|(?:\d+(?:\s+\d+)*)\s+)")


def strip_prefix(s: str) -> str:
    """'chapter 1 finding your audience' / '1 1 assess your market' -> bare title."""
    n = norm(s)
    for _ in range(2):
        n = PREFIX_RE.sub("", n, count=1).strip()
    return n or norm(s)


def title_score(a: str, b: str) -> float:
    return max(fuzz.ratio(norm(a), norm(b)), fuzz.ratio(strip_prefix(a), strip_prefix(b)))


LEAD_NUM_RE = re.compile(r"^\W*(?:(?:chapter|part|section|ch\.?)\s+)?(\d+(?:\.\d+)*)\b", re.I)


def lead_num(s: str):
    m = LEAD_NUM_RE.match(s)
    return m.group(1) if m else None


def scan_gaps(pages):
    """Printed-page ranges missing from the scan: two numbered pages whose printed numbers jump by 3+ more than
    their File-Markers, the new offset confirmed by the next numbered page (a single misread folio is no gap)."""
    ar = [(p["fm"], int(p["printed"])) for p in pages if p["printed"] and p["printed"].isdigit()]
    gaps = []
    for i in range(1, len(ar) - 1):
        (f1, n1), (f2, n2), (f3, n3) = ar[i - 1], ar[i], ar[i + 1]
        lo, hi = n1 + (f2 - f1), n2 - 1
        if hi - lo >= 2 and n3 - f3 == n2 - f2:
            gaps.append((lo, hi))
    return gaps


def match_toc(rows, headings, report, gaps=None):
    """Match each TOC row to a heading: in book order first, then anywhere (worksheet and sample lists in a
    TOC often point into the chapters). Group labels with no page link to their first entry. A page-less row
    indented under the row above (printed sub-topic bullets) with no heading of its own links to that parent
    section. A heading whose own number differs from the row's is never its match ('6 Review' / '4. Review')."""
    start, used = 0, set()
    for r in rows:
        best, best_i = 0, None
        rn = lead_num(r["title"])
        for rng in (range(start, len(headings)), range(len(headings))):
            for j in rng:
                if j in used:
                    continue
                if rn and lead_num(headings[j]["title"]) not in (None, rn):
                    continue
                # never a heading far from the row's printed page: a chapter whose heading is missing must not take
                # the same title inside a late appendix, which would also move the cursor past the rows between
                hp = str(headings[j].get("book_page") or "")
                if r["page"].strip().isdigit() and hp.isdigit() and abs(int(hp) - int(r["page"])) > 15:
                    continue
                s = title_score(r["title"], headings[j]["title"])
                # of two equal copies the one on the row's printed page wins (an overview page can repeat
                # '1.1 User Profile' before the section starts)
                here = s == 100 and r["page"].strip() and headings[j].get("book_page") is not None
                if here and str(headings[j]["book_page"]) == r["page"].strip():
                    s = 100.5
                if s > best:
                    best, best_i = s, j
                if s == 100.5 or (s == 100 and not here):
                    break
            if best >= 85:
                break
        if best_i is not None and best >= 85:
            r["id"], r["direct"] = headings[best_i]["id"], best_i
            used.add(best_i)
            if best_i >= start:
                start = best_i + 1
            if best < 100:
                report["warnings"].append(f"TOC '{r['title']}' matched heading "
                                          f"'{headings[best_i]['title']}' ({best:.0f}%)")
        else:
            r["id"] = None
    for i, r in enumerate(rows):
        # a row that repeats an earlier linked row (a part's own contents page lists 'Answer Key 333' again)
        # is a recap: same heading
        if r["id"] is None and r["page"].strip():
            def words(t):
                return set(re.findall(r"[a-z0-9]+", t.lower()))
            twin = next((x for x in rows[:i] if x.get("id") and x["page"].strip() == r["page"].strip()
                         and (title_score(r["title"], x["title"]) >= 90 or words(r["title"]) <= words(x["title"])
                              or words(x["title"]) <= words(r["title"]))), None)   # '50-Question Practice Exam'
            if twin:
                r["id"] = twin["id"]
                report["warnings"].append(f"TOC row '{r['title']}' repeats '{twin['title']}': same heading")
                continue
        if r["id"] is None and not r["page"].strip():
            parent = next((x for x in rows[:i][::-1] if x["page"].strip()), None)   # nearest entry with a page
            if parent and parent.get("id") and r["level"] > parent["level"]:
                r["id"], r["sub_of"] = parent["id"], parent["id"]
                report["warnings"].append(f"TOC sub-topic '{r['title']}' linked to its section '{parent['title']}'")
                continue
        if r["id"] is None and not r["page"].strip():
            nxt = next((x for x in rows[i + 1:] if x.get("id")), None)
            # in a TOC that prints no page numbers every row is page-less, so a chapter row whose heading is
            # missing would link to a later heading and pass the check. There only a row with entries below it is
            # a group label; in a paged TOC a page-less row stays a group label ('Appendices' over 'Appendix A' at
            # the same level)
            paged = sum(bool(x["page"].strip()) for x in rows) * 2 >= len(rows)
            if nxt and not paged and rows[i + 1:i + 2] and rows[i + 1]["level"] <= r["level"]:
                nxt = None
            if nxt:
                r["id"], r["grouped"] = nxt["id"], True
                report["warnings"].append(f"TOC group label '{r['title']}' linked to its first entry")
                continue
        # a row whose printed page lies in pages missing from the scan has no heading to link to: it stays a
        # plain row, listed in the report, not an error
        gap = next(((lo, hi) for lo, hi in (gaps or ()) if r["page"].strip().isdigit()
                    and lo <= int(r["page"].strip()) <= hi), None)
        if r["id"] is None and gap:
            r["missing"] = True
            report.setdefault("missing_from_scan", []).append(f"'{r['title']}' (p {r['page']})")
            report["warnings"].append(f"TOC entry '{r['title']}' (p {r['page']}) is in printed pages "
                                      f"{gap[0]}-{gap[1]}, missing from the scan: left unlinked")
            continue
        if r["id"] is None:
            report["errors"].append(f"TOC entry not found as heading: '{r['title']}' (p {r['page']})")
    # in a book whose Parts have their own headings, a Part row linked to the chapter below may have lost its
    # heading. A warning for the reader of the report, not an error: group labels ('Appendixes') look the same
    parts = [r for r in rows if r["level"] == 0 and r.get("id")]
    if any(not r.get("grouped") for r in parts):
        for r in parts:
            if r.get("grouped") and not re.match(r"appendi", r["title"].strip().lower()):
                report["warnings"].append(f"Part row without its own heading: '{r['title']}'")


def toc_table(rows):
    out = ["| Ch | Title | Page |", "|---|---|---|"]
    for r in rows:
        hid = r.get("id") or ""
        ch = ""                                 # from the printed title only: back matter gets no invented number
        t = re.match(r"(chapter|ch|appendix|part)\s+(\w+)", norm(r["title"]))
        if t and not r.get("sub_of"):
            k = num_of(t.group(2)) if t.group(1) in ("chapter", "ch", "part") else None
            val = str(k) if k is not None else t.group(2).upper()
            ch = {"chapter": "", "ch": "", "appendix": "App ", "part": "Part "}[t.group(1)] + val
        title = r["title"].replace("|", "\\|")
        link = f"[{title}](#{hid})" if hid else title
        out.append(f"| {ch} | {link} | {r['page']} |")
    return out


# ---------------------------------------------------------------- main assembly
def assemble(slug: str):
    root = book_dir(slug)
    manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    meta = yaml.safe_load((root / "meta.yaml").read_text(encoding="utf-8"))
    report = {"book": manifest["pdf"], "errors": [], "warnings": [], "removed_footnotes": [],
              "unreferenced_notes": [], "agent_flags": [], "empty_pages": [], "blank_pages": manifest["blank_pages"]}

    pages = load_pages(root, manifest, report["agent_flags"])
    report["empty_pages"] = [p["fm"] for p in pages if p["empty"]]
    assign_book_pages(pages, meta.get("book_page_overrides") or {}, report)
    toc_rows = parse_toc(pages)

    # a word hyphenated across a page break ("commu-" | "nication ...") is joined on the first page
    prev = None
    for p in pages:
        if p["empty"] or not p["lines"]:
            continue
        if prev is not None:
            li = max((i for i, ln in enumerate(prev["lines"]) if ln.strip()), default=None)
            fi = next((i for i, ln in enumerate(p["lines"]) if ln.strip()), None)
            if fi is not None and p["lines"][fi].lstrip().startswith((">", "#", "|", "- ")):
                # a box, heading or table opens the next page: the word continues in its first plain
                # paragraph ("envi-" | > **WARNING** ... | "ronment")
                fi = next((i for i, ln in enumerate(p["lines"]) if ln.strip()
                           and not ln.lstrip().startswith((">", "#", "|", "- ", "@@", "["))), fi)
            if li is not None and fi is not None:
                last, first = prev["lines"][li].rstrip(), p["lines"][fi].lstrip()
                m1 = re.search(r"([A-Za-z]+)-$", last)
                m2 = re.match(r"([a-z]+)(\S*)\s*", first)
                if m1 and m2 and not last.startswith(("#", "|", "@@")) and not first.startswith(("#", "|", "@@")):
                    prev["lines"][li] = last[:-1] + m2.group(1) + m2.group(2)
                    p["lines"][fi] = first[m2.end():]
        prev = p

    # merge tables continued across pages into the previous page
    prev = None
    for p in pages:
        if prev is not None and p["lines"]:
            idx = next((i for i, ln in enumerate(p["lines"]) if ln.strip()), None)
            if idx is not None and p["lines"][idx].strip() == "@@TABLE-CONTINUES":
                j = idx + 1
                rows = []
                while j < len(p["lines"]) and p["lines"][j].strip().startswith("|"):
                    rows.append(p["lines"][j])
                    j += 1
                if len(rows) >= 2 and set(rows[1].replace("|", "").strip()) <= set("-: "):
                    rows = rows[2:]   # drop repeated header
                while prev["lines"] and not prev["lines"][-1].strip():
                    prev["lines"].pop()
                prev["lines"].extend(rows)
                p["lines"] = p["lines"][j:]
        if not p["empty"]:
            prev = p

    # a chapter opener's own label or numeral left beside its heading ('CHAPTER 15:' or '### Chapter 11:' before
    # '## Chapter 15: ...', a lone '### 3' after '## Chapter 3: ...'): the heading already carries it, the line
    # only doubles it
    for p in pages:
        ls = p["lines"]
        for i, ln in enumerate(ls):
            m = CH_HEAD_RE.match(ln)
            if not m:
                continue
            label = f"{m.group(1).lower()} {m.group(2).lower()}"
            for step in (-1, 1):
                j = i + step
                while 0 <= j < len(ls) and not ls[j].strip():
                    j += step
                if 0 <= j < len(ls):
                    t = re.sub(r"^#{1,6}\s+", "", ls[j].strip()).rstrip(":.").strip().lower()
                    if t in (label, m.group(2).lower()):
                        report["warnings"].append(f"chapter label line '{ls[j].strip()}' dropped beside "
                                                  f"its heading (File-Marker {p['fm']})")
                        ls[j] = ""

    # headings -> ids (in book order)
    numbered = any(re.match(r"##\s+(?:chapter|ch\.?)\s+\w+", ln, re.I) for p in pages for ln in p["lines"])
    # chapters printed as a bare numeral + title ("## 1 The first steps") are numbered too, so an unnumbered
    # top-level heading ("Sources") gets a name ID, not a false chapter number
    numbered = numbered or (sum(1 for p in pages for ln in p["lines"]
                                       if re.match(r"##\s+\d{1,2}[.:]?\s+[A-Za-z]", ln)
                                       or re.match(r"##\s+(?:one|two|three|four|five|six|seven|eight|nine|ten)\.\s",
                                                   ln, re.I)) >= 3)
    # ... also '## 1: What Is Project Planning?' / '## 1. Start a Budget?' (an unnumbered 'How to Use This Book'
    # must not take ch-1 from chapter 1)
    toc_last = None
    if toc_rows:
        # heading levels follow the printed TOC (TOC level 1 = ##, 2 = ###, 3 = ####): reviewers guess levels
        # for sections they meet mid-book ("Rent or Buy?" written as ### for a TOC level 3)
        import copy
        pre = []
        for pi, p in enumerate(pages):
            for li, ln in enumerate(p["lines"]):
                h = HEADING_RE.match(ln)
                if h and not ln.startswith("\\#"):
                    pre.append({"title": re.sub(r"\s*\{#[^}]*\}\s*$", "", h.group(2).strip()), "id": f"h{len(pre)}",
                                "pos": (pi, li), "level": len(h.group(1)), "book_page": p.get("book_page")})
        rows2 = copy.deepcopy(toc_rows)
        match_toc(rows2, pre, {"warnings": [], "errors": []})
        # the heading of the last TOC row: an unnumbered ## after it is back matter, not a chapter
        # ("Design Credits" after the TOC's last entry "Indexes"). Only when that row matched.
        if rows2[-1].get("direct") is not None:
            toc_last = pre[rows2[-1]["direct"]]["pos"]
        for r in rows2:
            if r.get("direct") is None:
                continue
            h, want = pre[r["direct"]], r["level"] + 1
            pi, li = h["pos"]
            if 2 <= h["level"] <= 4 and 2 <= want <= 4 and want != h["level"]:
                pages[pi]["lines"][li] = "#" * want + pages[pi]["lines"][li][h["level"]:]
                report["warnings"].append(f"heading level from the TOC: '{h['title']}' {h['level']} -> {want} "
                                          f"(File-Marker {pages[pi]['fm']})")
            # ...and the TOC's wording: the heading takes the row's text ("Chapter 2: Finding..." next to
            # "1 Location and Space" in one book is inconsistent), so TOC and heading read the same.
            # Only the prefix form changes: same title once 'Chapter 2:' / '2' is stripped, different full text
            # (case alone never: a TOC printed in capitals keeps Title Case headings; other wording never: the
            # printed heading's words stay)
            if norm(h["title"]) != norm(r["title"]) and strip_prefix(h["title"]) == strip_prefix(r["title"]):
                hashes = re.match(r"#+", pages[pi]["lines"][li]).group(0)
                pages[pi]["lines"][li] = f"{hashes} {r['title'].strip()}"
                report["warnings"].append(f"heading wording from the TOC: '{h['title']}' -> '{r['title']}' "
                                          f"(File-Marker {pages[pi]['fm']})")
    ids = IdMaker(numbered)
    title_id = ids.unique("title")
    toc_end = max((r["fm"] for r in toc_rows), default=0)    # last contents page: before it = front matter
    headings = []
    for pi, p in enumerate(pages):
        new = []
        for li, ln in enumerate(p["lines"]):
            h = HEADING_RE.match(ln)
            if h and not ln.startswith("\\#"):
                level, text = len(h.group(1)), h.group(2).strip()
                text = re.sub(r"\s*\{#[^}]*\}\s*$", "", text)
                back = toc_last is not None and (pi, li) > toc_last
                hid, kind = ids.make(level, text, front=p["fm"] < toc_end or back, book_title=meta.get("Title"))
                headings.append({"id": hid, "title": text, "level": level, "kind": kind,
                                 "file_marker": p["fm"], "book_page": p["book_page"]})
                new.append(f"{'#' * level} {text} {{#{hid}}}")
                p.setdefault("scope", None)
            else:
                new.append(ln)
        p["lines"] = new

    match_toc(toc_rows, headings, report, scan_gaps(pages))
    toc_ids = {r.get("id") for r in toc_rows}
    for h in headings:
        if h["level"] == 2 and h["id"] not in toc_ids and toc_rows and h["id"] not in ("contents",):
            report["warnings"].append(f"Top-level heading not in printed TOC: '{h['title']}' "
                                      f"(File-Marker {h['file_marker']})")
        if h["kind"] == "app" and h["id"] not in toc_ids:
            report["errors"].append(f"Appendix without TOC link: '{h['title']}'")

    # footnotes: scope = current top-level heading
    style = meta.get("footnote_style", "plain")

    def page_key(raw, p):
        """A symbol note (*, dagger: s1-s4 from the N command) restarts on every page: several in one chapter
        must not all link to the first ('*' notes on consecutive pages). Numbered notes keep the chapter scope."""
        raw = {"*": "s1", "†": "s2", "‡": "s3", "§": "s4", "**": "s5", "***": "s6", "****": "s7"}.get(raw, raw)
        return f"p{p['fm']}{raw}" if re.fullmatch(r"s[1-7]", raw) else raw   # [^*] = N's [^s1]
    defs, refs = {}, []   # key -> (page, line idx)
    nth, nref = {}, {}    # occurrence count of a symbol note / mark on its page
    scope = "front"
    notes_mode = False
    plain_counter = 0
    plain_map = {}
    for p in pages:
        for i, ln in enumerate(p["lines"]):
            h = re.match(r"^(#{1,6}) .*\{#([^}]+)\}$", ln)
            # book-end notes grouped under bold labels ('### References' / '**Chapter 1**' / '[^1]: ...'): each
            # label sets the scope of the notes below it
            lab = re.fullmatch(r"\*\*([^*]{1,60})\*\*", ln.strip()) if notes_mode and not h else None
            if h and norm(ln.split("{#")[0].lstrip("# ")) in ("notes", "references", "endnotes", "sources",
                                                                       "chapter notes", "notes and references"):
                notes_mode = True
                if len(h.group(1)) <= 2:
                    scope = h.group(2).replace("-", "")
                continue
            if h or lab:
                lvl, hid = (len(h.group(1)), h.group(2)) if h else (9, "notes-group")
                if lvl <= 2:
                    notes_mode = hid.startswith("notes")
                    scope = hid.replace("-", "")
                elif notes_mode:
                    # endnote sub-heading -> scope of the chapter it names
                    title = norm(ln.split("{#")[0].lstrip("# ")) if h else norm(lab.group(1))
                    m = re.match(r"(chapter|ch) (\w+)", title)
                    target = None
                    if m and num_of(m.group(2)) is not None:
                        target = f"ch{num_of(m.group(2))}"
                    else:
                        for hh in headings:
                            if hh["level"] == 2 and norm(hh["title"]) == title:
                                target = hh["id"].replace("-", "")
                        if target is None and lab:          # 'Conclusion' for '## In Conclusion'
                            hh = next((x for x in headings if x["level"] == 2 and title
                                       and title_score(title, x["title"]) >= 90), None)
                            target = hh["id"].replace("-", "") if hh else None
                    scope = target or (hid.replace("-", "") if h else scope)
                continue
            d = FN_DEF_RE.match(ln)
            if d:
                key = f"{scope}-{page_key(d.group(1), p)}"
                # the n-th '*' note of a page belongs to the n-th '*' mark (two '*' notes on one page)
                if key in defs and re.search(r"-p\d+s[1-7]$", key):
                    nth[key] = nth.get(key, 1) + 1
                    key = f"{key}~{nth[key]}"
                if key in defs:
                    report["warnings"].append(f"Duplicate note {key} at File-Marker {p['fm']}")
                    key = f"{key}-{p['fm']}"
                defs[key] = (p, i, d.group(2))
                continue
            for m in FN_REF_RE.finditer(ln):
                key = f"{scope}-{page_key(m.group(1), p)}"
                if re.search(r"-p\d+s[1-7]$", key):
                    nref[key] = nref.get(key, 0) + 1
                    if nref[key] > 1:
                        key = f"{key}~{nref[key]}"
                refs.append((key, p, i, m.group(1)))

    # a numbered marker with no note of its own on a page whose '*' note nothing references is that note
    # ('pans.[^1]' in the text, '*Round cake pans...' at the foot, keyed as [^s1])
    used = {k for k, *_ in refs}
    for j, (key, p, i, raw) in enumerate(refs):
        alt = f"{key.rsplit('-', 1)[0]}-p{p['fm']}s1"
        if key not in defs and raw.isdigit() and alt in defs and alt not in used:
            refs[j] = (alt, p, i, raw)
            used.add(alt)
    # a repeated mark on one page that has fewer notes than marks keeps the page's first note
    for j, (key, p, i, raw) in enumerate(refs):
        if "~" in key and key not in defs and key.split("~")[0] in defs:
            refs[j] = (key.split("~")[0], p, i, raw)
    # a symbol mark whose note is printed at the foot of the NEXT page
    nxt = {a["fm"]: b["fm"] for a, b in zip(pages, pages[1:])}
    used = {k for k, *_ in refs}
    for j, (key, p, i, raw) in enumerate(refs):
        m = re.search(r"-p(\d+)(s[1-7])$", key)
        if key in defs or not m or p["fm"] not in nxt:
            continue
        cand = [k for k in defs if k not in used and re.search(rf"-p{nxt[p['fm']]}{m.group(2)}$", k)]
        if len(cand) == 1:
            refs[j] = (cand[0], p, i, raw)
            used.add(cand[0])
    ref_keys = {k for k, *_ in refs}
    # rewrite refs
    for key, p, i, raw in refs:
        if key in defs:
            if style == "plain":
                if key not in plain_map:
                    plain_counter += 1
                    plain_map[key] = str(plain_counter)
                new_id = plain_map[key]
            else:
                new_id = key
            p["lines"][i] = p["lines"][i].replace(f"[^{raw}]", f"[^{new_id}]", 1) \
                if f"[^{new_id}]" not in p["lines"][i] or new_id != raw else p["lines"][i]
        else:
            p["lines"][i] = p["lines"][i].replace(f"[^{raw}]", "", 1)
            report["removed_footnotes"].append({"file_marker": p["fm"], "book_page": p["book_page"],
                                                "marker": raw})
    for key, (p, i, text) in defs.items():
        marker = f"[Source: Book Page {p['book_page']} / File-Marker {{{p['fm']}}}]"
        if key in ref_keys:
            new_id = plain_map.get(key, key) if style == "plain" else key
            p["lines"][i] = f"[^{new_id}]: {marker} {text}"
        else:
            raw = re.sub(r"^p\d+(?=s[1-7]$)", "", key.split("-")[-1].split("~")[0])
            p["lines"][i] = f"Note {raw}: {text}"
            report["unreferenced_notes"].append({"file_marker": p["fm"], "note": raw,
                                                 "text": text[:80]})

    # build body
    out = []
    for p in pages:
        if p["empty"]:
            continue
        marker = f"[Source: Book Page {p['book_page']} / File-Marker {{{p['fm']}}}]"
        lines = p["lines"]
        while lines and not lines[0].strip():
            lines = lines[1:]
        while lines and not lines[-1].strip():
            lines = lines[:-1]
        if not lines:
            report["empty_pages"].append(p["fm"])
            continue
        block = [marker, ""]
        in_table = False
        for ln in lines:
            if ln.strip() == "@@TOC_HERE":
                if [b for b in block if b.strip()][-1].strip() != marker:
                    if block[-1].strip():
                        block.append("")
                    block.extend([marker, ""])
                block.extend(toc_table([r for r in toc_rows if r["fm"] == p["fm"]]))  # each TOC page shows only its own rows
                in_table = True
                continue
            if ln.strip().startswith("@@"):
                report["warnings"].append(f"Stray tag '{ln.strip()}' at File-Marker {p['fm']}")
                continue
            is_row = ln.lstrip().startswith("|")
            needs = (is_row and not in_table) or CHART_RE.match(ln)
            if needs:
                k = len(block) - 1
                while k >= 0 and not block[k].strip():
                    k -= 1
                if block[k].strip() != marker:
                    if block and block[-1].strip():
                        block.append("")
                    block.extend([marker, ""])
            in_table = is_row
            block.append(ln.rstrip())
        out.extend(block)
        out.append("")

    total = max(p["fm"] for p in pages if not p["empty"])
    yaml_block = [
        "---",
        f"Title: {json.dumps(meta['Title'], ensure_ascii=False)}",
        f"Author: {json.dumps(meta['Author'], ensure_ascii=False)}",
        f"Edition: {json.dumps(meta.get('Edition', 'Unknown Edition'), ensure_ascii=False)}",
        f"Total_Pages: {total}",
        f"Primary_Topics: {json.dumps(meta['Primary_Topics'], ensure_ascii=False)}",
        f"tags: {json.dumps(meta['tags'], ensure_ascii=False)}",
        "---",
        "",
        f"# {meta['Title']} {{#{title_id}}}",
        "",
    ]
    if not toc_rows:
        # No printed table of contents: never invent one; only mark it in the report.
        report["warnings"].append("No printed TOC in the book (none added)")
    text = "\n".join(yaml_block + out).rstrip() + "\n"
    text = re.sub(r"\n{3,}", "\n\n", text)

    out_d = out_dir()
    out_d.mkdir(parents=True, exist_ok=True)
    stem = Path(manifest["pdf"]).stem
    (out_d / f"{stem}.md").write_text(text, encoding="utf-8", newline="\n")
    (out_d / f"{stem}.txt").write_bytes((out_d / f"{stem}.md").read_bytes())
    sidecar = {
        "title": meta["Title"], "author": meta["Author"],
        "edition": meta.get("Edition", "Unknown Edition"), "total_pages": total,
        "primary_topics": meta["Primary_Topics"], "tags": meta["tags"],
        "pages": [{"file_marker": p["fm"], "book_page": p["book_page"]} for p in pages
                  if not p["empty"] and p["fm"] not in report["empty_pages"]],
        "headings": [{"id": title_id, "title": meta["Title"], "level": 1,
                      "file_marker": None, "book_page": None}] +
                    [{k: h[k] for k in ("id", "title", "level", "file_marker", "book_page")}
                     for h in headings],
    }
    (out_d / f"{stem}.json").write_text(json.dumps(sidecar, indent=2, ensure_ascii=False), encoding="utf-8")
    report["toc_entries"] = len(toc_rows)
    report["toc_linked"] = sum(1 for r in toc_rows if r.get("id"))
    report["headings"] = len(headings) + 1
    report["total_pages"] = total
    (root / "report.json").write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    return report
