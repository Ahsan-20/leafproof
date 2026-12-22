"""Content scan of a built book or of one rendered page, for problems that link and anchor checks can't see.

  dup_block       the same table/paragraph printed twice (e.g. the TOC repeated on every TOC page)
  page_hyphen     a word split across a page break left as "commu-"
  mid_split       a paragraph that ends mid-sentence followed by one starting lowercase
  junk_glyph      OCR bullet remnants (¢ ® ° ¤ ...) left in the text
  ai_caption      an OCR engine's own picture description left as text ("A black-and-white photograph shows...")
  broken_bold     a line with an odd number of ** markers ("- 12. Intern:** text")
  step_order      numbered step captions out of order on a page (5, 7, 6, 8: a grid read column-wise)
  hyphen_digit    a step numeral inside a broken word ("installa- 9 tions")
  unknown_words   words found nowhere else in the book (listed for review, not a failure)
  lone_digit      a digit between words that may be a leaked numeral ("along the 7 cut"; review only)
"""
import re
from collections import Counter
from pathlib import Path

from .vocabulary import english_word

# µ is printed text after a digit or bracket ("rated 60µ", "microns (µ)"); elsewhere it is OCR junk
# ¹ in a power of ten ("3.6 x 10¹³", "10⁻¹⁴") or on a one-letter variable ("d¹ = Diameter of Driven Pulley")
# is printed; a ¹ glued to a word ("house¹") or alone stays junk
# ¹ before a capital with a ² later in the paragraph numbers sentences ("¹Topic sentence. ²The meaning ...")
# ¹ before the fraction slash is a printed fraction ("¹⁄₁₆ inch", "1¹¹⁄₁₆", "¹⁵⁄₁₆"), not junk
# € only before an amount ("€10,000"); a lone "@" is a logo read by OCR ("recycled paper @")
# ® after "Inc. " is the printed registered mark, read with a space ("Example Press, Inc.®")
# ¢ after a digit is a price ("89¢", "75¢ DRINKS"), not a bullet remnant
JUNK = re.compile(r"(?<!\d)¢|[¤¦¨¬¶¸º¿�]|(?<!10)(?<![⁰¹²³⁴⁵⁶⁷⁸⁹⁻])(?<!\b[A-Za-z])¹(?![⁰¹²³⁴⁵⁶⁷⁸⁹]*⁄)(?![A-Z][^\n]*²)|(?<![\w$.])(?<!\.\s)®(?!\w)|(?<![\d(])(?<!\d )µ|€(?!\s?\d)|(?<!\S)(?<!\| )@(?!\S)(?!\s[$\d])(?!(?<=[A-Za-z] @)\s[A-Z][a-z])(?!(?<=[A-Za-z] @) [a-z]{2})(?!(?<=[A-Za-z] @) [A-Z]\b)")
# "@ $2/sq. ft." is a printed "at" before a price (cost tables), not a logo; so is "Jane Doe @ Example Design"
# between a word and a name (credits) and "the river @ the bridge" between two words
# µ after a number with a space is a printed unit ("500 µA", "0.03 µ"); "| @ X psig" opens a table cell
# (pressure setting)
# listed for review, never fail the gate. page_hyphen: the joinable cases are joined by assembly; what is left
# is a word whose second half follows a caption or label block, which is rare
REVIEW_ONLY = {"unknown_words", "lone_digit", "page_hyphen"}
# "## Index", also "## Indexes" / "### Subject Index" / "### Plant Index"
INGREDIENT_RE = re.compile(r"[\d½⅓⅔¼¾⅛⅜⅝⅞][\d½⅓⅔¼¾⅛⅜⅝⅞/ -]*\s*(?:cups?|tsp|tbsp|lb|oz|pkg|qt|pt|cans?|jars?|"
                           r"sticks?|medium|large|small|slices?|cloves?)\b", re.I)
INDEX_HEAD_RE = re.compile(r"#{1,3}\s+(?:[A-Za-z]+\s+){0,3}index(?:es)?\b", re.I)   # 'Plant Common Name Index'


def scan(md_path: Path, words=None) -> dict:
    return scan_text(md_path.read_text(encoding="utf-8"), words)


def scan_text(t: str, words=None) -> dict:
    """The scans on a text: a whole book file (scan) or one rendered page (page_check.py)."""
    body =t.split("\n---\n", 1)[-1]
    blocks = [b.strip() for b in body.split("\n\n") if b.strip()]
    issues = {}

    # big repeated blocks only: forms (____), letterheads and quote boxes repeat legitimately
    content = [b for b in blocks if len(b) > 200 and not b.startswith(("[Source", ">"))
               and "____" not in b]
    # a duplicate made by this program sits on the same or the next page (TOC repeated per TOC page, a moved
    # block rendered twice); copies farther apart are the book's own reprints (a form shown again in an appendix)
    fm, at = 0, {}
    for b in blocks:
        m = re.match(r"\[Source: .*File-Marker \{(\d+)\}\]", b)
        if m:
            fm = int(m.group(1))
        elif b in content:
            at.setdefault(b, []).append(fm)
    dups = [b[:60] for b, n in Counter(content).items() if n > 1
            and any(y - x <= 1 for x, y in zip(sorted(at[b]), sorted(at[b])[1:]))]
    if dups:
        issues["dup_block"] = dups

    ends = []
    for a, b in zip(blocks, blocks[1:]):
        if a.startswith("[Source") or b.startswith(("#", "|", ">", "- ", "[^")):
            continue
        if b.startswith("[Source") and re.search(r"[A-Za-z]-$", a) and not a.startswith(("#", "|")):
            ends.append(a[-30:])
    if ends:
        issues["page_hyphen"] = ends

    splits = []
    in_index = False                     # index entries are one per line ("brake pads" / "removing, 133")
    for a, b in zip(blocks, blocks[1:]):
        if a.startswith("#"):        # letter headings inside the index ("### A") don't end it
            if INDEX_HEAD_RE.match(a):
                in_index = True
            elif not (in_index and re.match(r"#{3,6}\s+\S{1,3}(\s*\{#[\w-]+\})?$", a)):
                in_index = False
        if in_index:
            continue
        if a.startswith(">") and b.startswith(">"):
            a, b = a[1:].strip(), b[1:].strip()          # quote box split in two
        elif a.startswith(("[", "#", "|", ">", "-")) or b.startswith(("[", "#", "|", ">", "-")):
            continue
        # list lines, not prose: a lettered item ('b. Attendance policy') and a recipe ingredient line
        # ('½ tsp. salt' / 'dash of pepper')
        if re.match(r"[a-z][.)]\s", b) or (len(a) <= 80 and INGREDIENT_RE.match(a)):
            continue
        # a drawing label (<= 6 words, no sentence mark) before body text is no broken sentence: render keeps
        # labels apart from the body ('Sheathing' / 'can rot...') and rejoins real column splits, so a short
        # block left here is a label
        if len(a.split()) <= 6 and not re.search(r"[.!?;]|:(?!\d)", a):    # '1:10 slope' is a ratio
            continue
        # a display formula after its lead-in ('... often used is' / 'w_i = z_i / (z_i + z_j)') is no broken
        # sentence: a short math line 'symbol = ...' with no run of prose words
        if re.match(r"[a-z][\w^{}]*\s*=\s", b) and len(b) <= 80 and not re.search(r"[a-z]{4,}\s+[a-z]{4,}", b):
            continue
        # a lettered form item ('e Credits related to other activities', 'f Was there any change', in reproduced
        # forms) starts its own line, it continues nothing
        if re.match(r"[a-z] [A-Z]", b):
            continue
        if re.search(r"[a-z,]$", a) and re.match(r"[a-z]", b):
            splits.append(a[-25:] + " // " + b[:25])
    if splits:
        issues["mid_split"] = splits

    bold = [ln[:60] for ln in body.splitlines()
            if not ln.startswith("|") and ln.count("**") % 2 == 1]
    if bold:
        issues["broken_bold"] = bold

    caps = [ln[:60] for ln in body.splitlines() if re.match(r"^(?:(?:A|An)\s+(?:[\w-]+\s+){0,4}(?:photograph|photo|image|illustration)\s+(?:of|shows|showing|depicting|depicts|framed|featuring)\b|Photo: |Logo (?:for|of) )", ln.strip())]
    if caps:
        issues["ai_caption"] = caps

    junk = [m.group(0) for m in re.finditer(r".{0,25}" + JUNK.pattern + r".{0,15}", body)]
    if junk:
        issues["junk_glyph"] = junk

    # step captions out of order (5, 7, 6, 8), "installa- 9 tions", "along the 7 cut"
    order = []
    for page in re.split(r"(?m)^(?=\[Source: )", body):
        nums = [int(n) for n in re.findall(r"(?m)^(\d{1,2})\. \*\*", page)]
        if any(b < a and b != 1 for a, b in zip(nums, nums[1:])):
            fm = re.search(r"File-Marker \{(\d+)\}", page)
            order.append(f"File-Marker {fm.group(1) if fm else '?'}: steps {nums}")
    if order:
        issues["step_order"] = order
    hy = [m.group(0) for m in re.finditer(r"\b[a-z]{2,}- \d{1,2} [a-z]{2,}\b", body)]
    if hy:
        issues["hyphen_digit"] = hy
    # front sections such as "Safety" must not take a chapter's ID ({#ch-1}, leaving Chapter 1 as {#ch-1-2})
    chap = []
    for m in re.finditer(r"(?m)^#{1,3} (?:Chapter|CHAPTER|Ch\.) (\w+)\b.*\{#([\w-]+)\}\s*$", body):
        num = m.group(1).lower()
        num = str(["zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven",
                   "twelve", "thirteen", "fourteen", "fifteen", "sixteen", "seventeen", "eighteen", "nineteen",
                   "twenty"].index(num)) if not num.isdigit() and num in (
            "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen "
            "seventeen eighteen nineteen twenty").split() else num
        # a ### 'Chapter N' inside another chapter is a section about something called that ('Chapter 11' /
        # 'Chapter 7' bankruptcy); it fails only as the chapter's own label kept twice
        if m.group(0).startswith("###") and num.isdigit():
            cur = re.findall(r"(?m)^## .*\{#ch-(\d+)\}\s*$", body[:m.start()])
            if cur and int(cur[-1]) != int(num):
                continue
            # ... and a per-chapter subhead inside the Notes / References section ('### Chapter 15: Further Work'
            # {#notes-13}, endnotes grouped by chapter)
            if re.match(r"(notes|references|bibliography|endnotes)\b", m.group(2)):
                continue
        if num.isdigit() and not re.fullmatch(rf"ch-{int(num)}", m.group(2)):
            chap.append(m.group(0)[:70])
    # front matter before the contents must not take {#ch-1} (a publisher's credits), and the book title repeated
    # on the cover or title page must not become {#part-1}, {#part-2}
    toc_row = re.search(r"(?m)^\|.*\]\(#[\w-]+\)", body)
    if toc_row:
        chap += [m.group(0)[:70] for m in re.finditer(r"(?m)^## .*\{#ch-\d+\}\s*$", body[:toc_row.start()])]
    ttl = re.search(r'(?m)^Title: "(.*)"\s*$', t)
    if ttl:
        t = ttl.group(1).split(":")[0].strip().lower()
        chap += [m.group(0)[:70] for m in re.finditer(r"(?m)^# (.+?) \{#part-\d+\}\s*$", body)
                 if m.group(1).strip().lower() in (t, ttl.group(1).strip().lower())]
    if chap:
        issues["chapter_id"] = chap
    # index entries run together into one paragraph ("Acorn squash, 51 Almonds, 14-17")
    merged, in_idx = [], False
    for b in blocks:
        if b.startswith("#"):
            if INDEX_HEAD_RE.match(b):
                in_idx = True
            elif not (in_idx and re.match(r"#{3,6}\s+\S{1,3}(\s*\{#[\w-]+\})?$", b)):
                in_idx = False
            continue
        # counted per ';' segment: a printed run-in sub-entry list ('tables: Value of a $1000 Bond 134; ...')
        # has numbers before capitals inside its titles
        if in_idx and not b.startswith(("[", "|", ">", "- ")) and \
                max(len(re.findall(r"\d[,.]?\s+(?!See\b)[A-Z][a-z]", s)) for s in b.split(";")) >= 2:
            merged.append(b[:60])
    if merged:
        issues["index_merged"] = merged
    # a list item still starting with the OCR reading of its bullet ("- @ Wrecking bar", "- m 16d nails",
    # "- e — Asking price")
    bj = re.findall(r"(?m)^(?:> )?- (?:[@¢©®•°=*·+]|mw|m=|m(?= \d)|e(?= —| [A-Z]))\s+\S.{0,25}", body)
    if bj:
        issues["bullet_junk"] = bj
    lone = [m.group(0) for ln in body.splitlines() if not ln.startswith(("|", "#", "["))
            for m in re.finditer(r"\b[a-z]{3,} \d \b(?:cut|place|the|of|with)\b", ln)]
    if lone:
        issues["lone_digit"] = lone[:40]                 # review list (legit text: "use 2 screws")

    if words is not None:                                # the book's OCR words: anything else is worth a look
        tok = Counter(re.findall(r"\b[a-z]{4,}\b", body.lower()))
        unk = sorted(w for w in tok if w not in words and not english_word(w)
                     and w not in ("frontmatter", "backmatter"))
        if unk:
            issues["unknown_words"] = unk[:60]
    return issues
