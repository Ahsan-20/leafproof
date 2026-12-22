"""What the pipeline must know about a book before its pages are annotated: title and author (meta.yaml), the house
rules for its reviewers (brief.md) and its printed table of contents (ann/NNNN.txt of the contents pages).

`leafproof describe` writes a first version of all three from the drafts, without any AI. The /leafproof:convert
skill lets an agent look at the title, copyright and contents pages and write them properly instead.
"""
import re

import pypdfium2 as pdfium
import yaml

from .draft import draft_hash, ocr_lines
from .workspace import book_dir, manifest, source_pdf

ROMAN_PAGE = r"[ivxlc]{1,7}"
CONTENTS_RE = re.compile(r"(?:table of )?contents", re.I)
ROW_RE = re.compile(rf"^(?P<title>.*?[A-Za-z].*?)(?:[\s.·…_-]*\s|[.·…_]{{2,}})(?P<page>\d{{1,4}}|{ROMAN_PAGE})\s*$")
NUMBERED_RE = re.compile(r"(?:\d{1,2}|[IVXL]+)\.\s")                      # an entry printed "7. Title" or "IV. Title"
LABEL_RE = re.compile(r"(?:chapter|part)\s+(?:\d{1,2}|[ivxl]+)[.:]?|appendix\s+[A-Z\d][.:]?", re.I)
TOP_RE = re.compile(r"(?:chapter|appendix|introduction|preface|foreword|prologue|epilogue|conclusion|afterword|index|"
                    r"notes|bibliography|glossary|acknowledge?ments?|about the authors?|references)\b", re.I)

BRIEF = """\
# Brief: {title}

Written by `leafproof describe` from the drafts. Correct it before a review: every reviewer reads it first.

## Table of contents
The exact wording and level of every heading is in: {toc}.
Levels: 0 = part (`H1`), 1 = chapter or appendix (`H2`), 2 = section (`H3`), 3 = sub-section (`H4`).
A title printed inside a chapter that is not in the contents is `H3` (or `H4` under an `H3`).

## Recurring elements
One row per element that repeats in the book, each with exactly one command.

| Element (as printed) | Command | Output |
|---|---|---|
| Tip, note or warning box | Q (its title line K) | `> **TIP** text` |
"""


def toc_page(lines: list, before: bool) -> list:
    """The rows of a contents page: [(title, page)]; [] when the page is not one. before: the page before it was."""
    text = [ln["text"].strip() for ln in lines]
    titled = any(CONTENTS_RE.fullmatch(t.strip(" .:")) for t in text[:4])
    rows, carry = [], ""
    for t in text:
        if LABEL_RE.fullmatch(t):
            carry = t                                                       # "Chapter 1" alone: its title follows
            continue
        if NUMBERED_RE.match(t) and NUMBERED_RE.match(carry):
            rows.append((carry, ""))                                        # the entry before has no page number
            carry = ""
        if CONTENTS_RE.fullmatch(t.strip(" .:")) or re.fullmatch(r"page|\d+|" + ROMAN_PAGE, t, re.I):
            continue
        m = ROW_RE.match(t)
        if m:
            rows.append((f"{carry} {m['title']}".strip(" ."), m["page"]))
            carry = ""
        else:
            carry = f"{carry} {t}".strip() if len(t) < 90 else ""        # a title that wraps, or its chapter label
    enough = len(rows) >= 3 and len(rows) >= 0.5 * len(text)
    return rows if enough and (titled or before) else []


def toc_level(title: str, chapters: str) -> int:
    """0 = part, 1 = chapter, 2 = section. chapters: how the book numbers its chapters (see toc_style)."""
    if re.match(r"part\s+\w+", title, re.I):
        return 0
    if chapters == "roman":
        return 1 if TOP_RE.match(title) or re.match(r"[IVXL]+\.\s", title) else 2
    return 1 if chapters == "none" or TOP_RE.match(title) or re.match(r"\d{1,2}[.:]?\s", title) else 2


def toc_style(titles: list) -> str:
    """roman ("II. Usage", with numbered sections below), arabic ("Chapter 2", "2. Usage"), or none."""
    if sum(bool(re.match(r"[IVXL]+\.\s", t)) for t in titles) >= 2:
        return "roman"
    return "arabic" if any(re.match(r"chapter\s+\w+|\d{1,2}[.:]?\s", t, re.I) for t in titles) else "none"


def write_toc(slug: str) -> list:
    """Annotations for the contents pages (first quarter of the book); returns their File-Markers."""
    pages = manifest(slug)["pages"]
    found, before = {}, False
    for fm in pages[:max(12, len(pages) // 4)]:
        rows = toc_page(ocr_lines(slug, fm), before)
        if rows:
            found[fm] = rows
        elif found:
            break
        before = bool(rows)
    style = toc_style([t for rows in found.values() for t, _ in rows])
    ann = book_dir(slug) / "ann"
    ann.mkdir(exist_ok=True)
    for fm, rows in found.items():
        (ann / f"{fm:04d}.txt").write_text("\n".join(
            [f"# draft:{draft_hash(ocr_lines(slug, fm))}", "@@PAGE none", "TOC", "| Level | Title | Page |", "|---|---|---|"]
            + [f"| {toc_level(t, style)} | {t.replace('|', '/')} | {p} |" for t, p in rows]) + "\n", encoding="utf-8")
    return list(found)


def describe(slug: str) -> None:
    """Write whatever is missing of meta.yaml, brief.md and the contents annotations; never overwrite."""
    d = book_dir(slug)
    toc = sorted(int(f.stem) for f in (d / "ann").glob("*.txt")) if (d / "ann").exists() else []
    if not toc:
        toc = write_toc(slug)
        print(f"  contents pages: {toc or 'none found (headings come from the page layout alone)'}")
    info = pdfium.PdfDocument(source_pdf(slug)).get_metadata_dict()
    title = (info.get("Title") or "").strip() or source_pdf(slug).stem.replace("_", " ").strip()
    if not (d / "meta.yaml").exists():
        meta = {"Title": title, "Author": (info.get("Author") or "").strip() or "Unknown Author",
                "Edition": "Unknown Edition", "Primary_Topics": [], "tags": []}
        (d / "meta.yaml").write_text("# From the PDF's own properties: check these against the title page.\n"
                                     + yaml.safe_dump(meta, sort_keys=False, allow_unicode=True), encoding="utf-8")
        print(f"  wrote work/{slug}/meta.yaml (check title and author)")
    if not (d / "brief.md").exists():
        (d / "brief.md").write_text(BRIEF.format(title=title, toc=", ".join(f"ann/{p:04d}.txt" for p in toc)
                                                 or "(no contents page)"), encoding="utf-8")
        print(f"  wrote work/{slug}/brief.md")
