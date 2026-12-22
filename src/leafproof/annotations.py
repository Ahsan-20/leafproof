"""Annotations: parse a page's annotation file and render it with the OCR lines into Markdown.

Reads work/<book>/ann/NNNN.txt (or ann_auto/), the OCR lines, ocr/NNNN.tsv, layout/NNNN.json and meta.yaml;
writes work/<book>/md/NNNN.md. Annotations are short commands on numbered OCR lines, so page text is never
retyped.
"""
import json
import re

import yaml

from .draft import draft_hash, ocr_lines, region_labels
from .imaging import parse_tsv
from .vocabulary import join_lines
from .workspace import book_dir

# OCR readings of a square or round bullet glyph ("m Basic carpentry tools", "a Sledgehammer", "m= 1x3s",
# "@ Caulking gun", "+ Any Area"). Only used on bullet lines.
BULLET_RE = re.compile(r"^(?:[»▶>](?=[A-Z])|(?:[•●▪■◆♦¢°®©™=*·+@»▶>-]{1,2}|m[=w]?|p[>»])\s+(?=[A-Z0-9\"“‘'($]|\*\*[A-Z])"
                        r"|(?:e|a|w|o)[¢©®°•]?\s+(?:—\s+)?(?=[A-Z]))")  # a letter-like glyph only before a capital ("a 4.5-amp" stays)
# a real bullet glyph is never text, also before a lowercase item ("• the company name"); a glyph alone on its
# line (the reader writes "-", then the item on the next line) marks the next line as an item
BULLET_LC_RE = re.compile(r"^(?:-\s+)?[•●▪■◆]\s+(?=[a-z])")
LONE_GLYPH_RE = re.compile(r"\s*[•●▪■◆·-]\s*")
# "e¢" is a round bullet read as e + cent sign; "»" and ">" are arrow bullets (a leading ">" would otherwise
# render as a blockquote). Bold may follow the glyph ("= **Gutters.**"), or a dash ("e — Asking price").
LIST_START_RE = re.compile(r"^(?:\d{1,3}\.|\(?[a-z]\)|\([ivx]+\)|[ivx]+\.)\s")
# a symbol note often sits right against its text ('*Shaped pans are...'); without this it is glued to the
# paragraph above instead of becoming a note. A table's second note is printed '**' ('**Maximum yield...'):
# its own mark, never a second '*'
FN_DEF_RE = re.compile(r"^(\d{1,3}(?=\.?\s)|\*{1,4}|[†‡§])\.?\s*")
SYM = {"*": "s1", "†": "s2", "‡": "s3", "§": "s4", "**": "s5", "***": "s6", "****": "s7"}   # one id per mark



PIPE_I_RE = re.compile("(?:(?<=^)|(?<=[\\s\"\u201c(]))\\|(?=[\\s\u2019'])")


# ---------------------------------------------------------------- annotations
def parse_nums(spec: str) -> list:
    nums = []
    for part in spec.replace(" ", "").split(","):
        if not part:
            continue
        if "-" in part:
            a, b = part.split("-", 1)
            nums += list(range(int(a), int(b) + 1))
        else:
            nums.append(int(part))
    return nums


def parse_ann(text: str) -> dict:
    a = {"page": "none", "drop": set(), "heads": {}, "fix": [], "repl": {}, "add": {}, "newpar": set(),
         "join": set(), "bullets": set(), "quote": set(), "tables": [], "charts": {}, "notes": set(),
         "empty": False, "toc": [], "flags": [], "bold": set(), "moves": [], "draft": None, "keep": [],
         "autotables": []}
    lines = text.replace("\r\n", "\n").split("\n")
    i = 0
    while i < len(lines):
        ln = lines[i].rstrip()
        s = ln.strip()
        i += 1
        m = re.match(r"#\s*draft:\s*([0-9a-f]{8})\b", s)
        if m:
            a["draft"] = m.group(1)
            continue
        if not s or s.startswith("#"):
            continue
        m = re.match(r"@@PAGE\s+(\S+)", s)
        if m:
            a["page"] = m.group(1)
            continue
        if s in ("E", "@@EMPTY"):
            a["empty"] = True
            continue
        if s.startswith("FLAG"):
            a["flags"].append(s[4:].strip(" :"))
            continue
        if s == "TOC":
            while i < len(lines) and lines[i].strip().startswith("|"):
                a["toc"].append(lines[i].strip())
                i += 1
            continue
        m = re.match(r"T\s+([\d,\s-]+)$", s)
        if m:
            rows = []
            while i < len(lines) and lines[i].strip().startswith("|"):
                rows.append(lines[i].strip())
                i += 1
            nums = parse_nums(m.group(1))
            if rows and not re.fullmatch(r"\|(?:\s*:?-+:?\s*\|)+", rows[1].strip() if len(rows) > 1 else ""):
                rows.insert(1, "|" + "---|" * (len(re.findall(r"(?<!\\)\|", rows[0].strip())) - 1))   # left out: no table without it
            a["tables"].append((nums, rows))
            continue
        m = re.match(r"H([1-5])\s+([\d,\s-]+?)(?:\s*=\s*(.+))?$", s)
        if m:
            nums = parse_nums(m.group(2))
            a["heads"][nums[0]] = (int(m.group(1)), m.group(3), nums[1:])
            continue
        m = re.match(r"F\s+(\d+)\s*:\s*(.+?)\s*->\s*(.*)$", s)
        if m:
            a["fix"].append((int(m.group(1)), m.group(2), m.group(3)))
            continue
        m = re.match(r"R\s+(\d+)\s*=\s*(.*)$", s)
        if m:
            a["repl"][int(m.group(1))] = m.group(2)
            continue
        m = re.match(r"A\s+(\d+)\s*=\s*(.*)$", s)
        if m:
            a["add"].setdefault(int(m.group(1)), []).append(m.group(2))
            continue
        m = re.match(r"C\s+(\d+)\s*=\s*(.*)$", s)
        if m:
            a["charts"].setdefault(int(m.group(1)), []).append(m.group(2))
            continue
        m = re.match(r"TA\s+(\d+)\s*-\s*(\d+)$", s)
        if m:   # "TA 2-55": table built by code from the OCR words (line 2 = header row); no retyping
            a["autotables"].append((int(m.group(1)), int(m.group(2))))
            continue
        m = re.match(r"X\s+([\d,\s-]+)$", s)
        if m:   # "X 5-8": printed text on a TOC page (chapter blurbs), kept after the TOC table
            a["keep"].append(parse_nums(m.group(1)))
            continue
        m = re.match(r"M\s+([\d,\s-]+?)\s*>\s*(\d+)$", s)
        if m:   # "M 12-15 > 30": move OCR lines 12-15 to just after line 30 (0 = top); reading order without retyping
            a["moves"].append((parse_nums(m.group(1)), int(m.group(2))))
            continue
        m = re.match(r"K\s+([\d,\s-]+?)\s*=\s*(.+)$", s)
        if m:   # "K 2,3 = **Label**" is accepted too: first line becomes the bold label, the rest is dropped
            nums = parse_nums(m.group(1))
            a["repl"][nums[0]] = m.group(2).strip().strip("*").strip()
            a["bold"].add(nums[0])
            a["drop"].update(nums[1:])
            continue
        m = re.match(r"([DPJBQNK])\s+([\d,\s-]+)$", s)
        if m:
            key = {"D": "drop", "P": "newpar", "J": "join", "B": "bullets", "Q": "quote", "N": "notes",
                   "K": "bold"}[m.group(1)]
            a[key].update(parse_nums(m.group(2)))
            continue
        a["flags"].append(f"unparsed annotation line: {s[:60]}")
    return a


def title_case(s: str) -> str:
    if sum(c.isupper() for c in s) < 0.8 * max(1, sum(c.isalpha() for c in s)):
        return s
    small = {"a", "an", "and", "as", "at", "but", "by", "for", "in", "of", "on", "or", "the", "to", "vs", "with"}
    words = s.lower().split()
    return " ".join(w if (i and w in small) else w[:1].upper() + w[1:] for i, w in enumerate(words))


def pipe_or_i(m):
    """'|' between two capitalised words ("LONDON | PARIS") is a printed separator, else the word I."""
    s = m.string
    before = re.search(r"([A-Za-z]+)\s*$", s[:m.start()])
    after = re.match(r"\s*([A-Za-z]+)", s[m.end():])
    if before and after and all(w.group(1).isupper() and len(w.group(1)) >= 3 for w in (before, after)):
        return "|"
    return "I"


STEP_RE = re.compile(r"^(\d{1,2})\.?\s+(?:\*\*)?([A-Z][A-Z0-9’',&/()\- ]*[A-Z0-9)]\.)(?:\*\*)?(?:\s+(\S.*))?$")


def step_caption(para: str) -> str:
    """'5 SAND THE EDGES. Text' -> '5. **Sand the Edges.** Text' (only all-caps lead-ins)."""
    m = STEP_RE.match(para)
    if not m or not re.search(r"[A-Z]{3}", m.group(2)):
        return para
    return f"{m.group(1)}. **{title_case(m.group(2))}**" + (f" {m.group(3)}" if m.group(3) else "")


CAPS_LEAD_RE = re.compile(r"^((?:[A-Z][A-Z0-9’'&/,\-]*[A-Z0-9’':](?:\s+|$)){1,8})(?=[A-Z]?[a-z]|[(“\"‘'])")


def bold_lead(t: str) -> str:
    """Printed bold caps lead-in of a caption or box ("TIP Cover the hole", "SAND THE TOP EDGE that
    shows") -> "**TIP** Cover the hole". Text is unchanged; only the bold the book prints is added."""
    if t.startswith("**"):
        return t
    m = CAPS_LEAD_RE.match(t)
    if not m or len(re.sub(r"\W", "", m.group(1))) < 3:
        return t
    return f"**{m.group(1).rstrip()}** {t[m.end():]}"


BOX_LABEL_RE = re.compile(r"^(PRO TIP|SMART TIP|TIP|NOTE|CAUTION|WARNING|SAFETY FIRST|SAFETY)\s+(?=\S)")
# a box label printed on its own line above the box text ("tip", "warning", "stat fact", "bright idea",
# "aha!"); on its own it would render as a one-word quote
BOX_ALONE_RE = re.compile(r"(?i)(?:pro tip|smart tip|tip|note|caution|warning|safety first|safety|stat fact|"
                          r"bright idea|aha!?|dollar stretcher|save|beware!?|fun fact|red tape|trivia)[.:!]?")


def box_lead(q: str) -> str:
    """A box's printed label is bold in ONE form on every page ("> **TIP** text"); bold_lead alone misses
    "TIP A second coat ..." (single-letter word after the label)."""
    m = BOX_LABEL_RE.match(q)
    return f"**{m.group(1)}** {q[m.end():]}" if m else bold_lead(q)


FRACTION_GLYPH = {"1/2": "½", "1/4": "¼", "3/4": "¾", "1/8": "⅛", "3/8": "⅜", "5/8": "⅝", "7/8": "⅞",
                  "1/3": "⅓", "2/3": "⅔"}
SUP, SUB = str.maketrans("0123456789", "⁰¹²³⁴⁵⁶⁷⁸⁹"), str.maketrans("0123456789", "₀₁₂₃₄₅₆₇₈₉")
FRACTION_RE = re.compile(r"(?<![\d/.,])(?:(\d{1,3}) )?([1-9]\d?)/(2|3|4|8|16|32|64)(?![\d/])")


def glyph_fractions(t: str, printed=frozenset()) -> str:
    """'1 1/2 in.' -> '1½ in.', '5/16-in.' -> '⁵⁄₁₆-in.' for slash fractions the page's OCR never read.
    Tesseract reads a printed slash fraction cleanly ('9 3/4') but never a glyph (¾ -> '%', '34-in.', 'Vie'), so
    a slash fraction that is not in the OCR was typed by a reviewer from a printed glyph.
    `printed` = fractions in the OCR text. Improper ones ('5/4 x 6' lumber) stay as printed."""
    def sub(m):
        whole, num, den = m.group(1), int(m.group(2)), int(m.group(3))
        if num >= den or f"{num}/{den}" in printed:
            return m.group(0)
        f = FRACTION_GLYPH.get(f"{num}/{den}") or f"{str(num).translate(SUP)}⁄{str(den).translate(SUB)}"
        return (whole or "") + f
    return FRACTION_RE.sub(sub, t)


def add_block(extra: str):
    """An A line: '#### Title' is a heading the OCR missed, anything else a new paragraph."""
    m = re.match(r"(#{1,6})\s+(.+)$", extra.strip())
    # a lone '#' before an ALL-CAPS label is the printed number sign ('# OF ITEMS SOLD', a chart axis label): as a
    # heading it would make a fake Part; it stays text, bold so Markdown does not read a heading
    if m and m.group(1) == "#" and not re.search(r"[a-z]", m.group(2)) and re.search(r"[A-Z]", m.group(2)):
        return ("p", ["**" + extra.strip() + "**"])
    if not m:      # an item typed with the OCR's bullet glyph ("A 83 = @ Seeds not in good contact")
        extra = re.sub(r"^[•●▪■◆♦@]\s+", "- ", extra.strip())
    return ("h", m.group(1) + " " + m.group(2)) if m else ("p", [extra])


def auto_table(slug: str, fm: int, first: int, last: int, fixes: list) -> tuple:
    """TA first-last: a Markdown grid from the OCR words of lines first..last. Line `first` is the header: its
    word groups (split at wide gaps) give the columns; a row ends where a gap taller than 0.7 line heights
    crosses the whole table; low-confidence words (photo noise inside a cell) are dropped. F fixes on these
    lines are applied to the cells. Code builds the grid, so no reviewer has to
    write a table out cell by cell."""
    tsv = (book_dir(slug) / "ocr" / f"{fm:04d}.tsv").read_text(encoding="utf-8")
    words, lines = parse_tsv(tsv)
    keys = list(dict.fromkeys((w["block"], w["par"], w["line"]) for w in words))
    by_n = {i: [w for w in words if (w["block"], w["par"], w["line"]) == k] for i, k in enumerate(keys, 1)}
    # junk tokens ("—", "_": rules and bars read by OCR) bridge the column gaps of the header and merge columns,
    # so they never take part in the column split
    head = sorted((w for w in by_n.get(first, []) if re.search(r"[A-Za-z0-9]", w["text"])), key=lambda w: w["x"])
    if not head:
        return [], [f"@@FLAG TA {first}-{last}: header line not found"]
    hs = sorted(w["h"] for w in head)
    gap = 1.5 * hs[len(hs) // 2]
    groups = [[head[0]]]
    for a, b in zip(head, head[1:]):
        (groups.append([b]) if b["x"] - (a["x"] + a["w"]) > gap else groups[-1].append(b))
    lay = book_dir(slug) / "layout" / f"{fm:04d}.json"
    pics = [b["bbox"] for b in json.loads(lay.read_text(encoding="utf-8"))["boxes"]
            if b["label"] in ("image", "chart")] if lay.exists() else []
    inside = lambda w, p: p[0] <= w["x"] + w["w"] / 2 <= p[2] and p[1] <= w["y"] + w["h"] / 2 <= p[3]  # noqa: E731
    # a picture box that holds a large share of the table's own words is the table area, not a photo inside it
    # (a table framed by its drawing would lose every cell)
    tw = [w for n in range(first + 1, last + 1) for w in by_n.get(n, [])]
    pics = [p for p in pics if not tw or sum(inside(w, p) for w in tw) <= 0.3 * len(tw)]
    in_pic = lambda w: any(inside(w, p) for p in pics)  # noqa: E731
    # low-confidence words are dropped (photo noise, show-through), except numbers (Tesseract can give a correct
    # "(50'-120');" 5% confidence) and words an F fix on that line names (a glued "witha": the reviewer saw it on
    # the page; dropping it loses the word and fails the fix)
    named = {(n, t) for n, old, _ in fixes for t in old.split()}
    # the reader writes fraction glyphs; a cell that is only '¾"' is a value and must be kept
    cell_re = r"[A-Za-z0-9½¼¾⅛⅜⅝⅞⅓⅔]"
    body = [(n, w) for n in range(first + 1, last + 1) for w in by_n.get(n, [])
            if (w["conf"] >= 40 or re.search(r"\d", w["text"]) or (n, w["text"]) in named)
            and not in_pic(w) and re.search(cell_re, w["text"])]
    # a header group is split again at an empty vertical strip that runs through every body row, when header
    # words sit on both sides of it (glued header words "PlantName", "SizeandZone" leave small header gaps);
    # a strip outside the header words ("$ | 3,332") never makes a column
    if body:
        bh = sorted(w["h"] for _, w in body)[len(body) // 2]
        split = []
        for g in groups:
            parts = [[g[0]]]
            for a, b in zip(g, g[1:]):
                lo, hi = int(a["x"] + a["w"] / 2), int(b["x"] + b["w"] / 2)     # centre to centre: the header
                empty = [x for x in range(lo, hi)                                 # words may touch the gutter
                         if not any(w["x"] <= x <= w["x"] + w["w"] for _, w in body)]
                runs, run = [], 0
                for x0, x1 in zip(empty, empty[1:] + [None]):
                    run += 1
                    if x1 != x0 + 1:
                        runs.append((run, x0 - run + 1, x0))
                        run = 0
                # a real gutter has body text on both sides inside this header group ("If this is the
                # problem:" sits above one column whose entries start right of "If": no split)
                big = max(runs) if runs else (0, 0, 0)
                cx = lambda w: w["x"] + w["w"] / 2      # noqa: E731
                left = any(parts[-1][0]["x"] <= cx(w) < big[1] for _, w in body)
                right = any(big[2] < cx(w) <= b["x"] + b["w"] for _, w in body)
                (parts.append([b]) if big[0] >= 0.8 * bh and left and right else parts[-1].append(b))
            split += parts
        groups = split
    bounds = [(g[-1]["x"] + g[-1]["w"] + h[0]["x"]) / 2 for g, h in zip(groups, groups[1:])]
    col = lambda w: sum(1 for b in bounds if w["x"] + w["w"] / 2 > b)     # noqa: E731
    # each boundary moves to the emptiest x between its two header columns (the real gutter): a long title
    # in column 1 ("Engine/flywheel won't rotate") crosses the midpoint of the header gap
    for k, (g, h) in enumerate(zip(groups, groups[1:])):
        lo, hi = int(g[-1]["x"] + g[-1]["w"]), int(h[0]["x"])
        if hi - lo > 4:
            cover = lambda x: sum(1 for _, w in body if w["x"] <= x <= w["x"] + w["w"])   # noqa: E731
            best = min(range(lo, hi, 2), key=lambda x: (cover(x), -x))
            bounds[k] = best
    lh = sorted(w["h"] for _, w in body)[len(body) // 2] if body else 20
    rows, cur, bottom = [], None, None
    for n in range(first + 1, last + 1):
        ws = [w for m, w in body if m == n]
        if not ws:
            continue
        top = min(w["y"] for w in ws)
        if cur is None or top - bottom > 0.7 * lh:
            cur = [[] for _ in groups]
            rows.append(cur)
            bottom = top
        for w in sorted(ws, key=lambda w: w["x"]):
            cur[col(w)].append((n, w["text"]))
        bottom = max(bottom, max(w["y"] + w["h"] for w in ws))
    cells = [[" ".join(t for _, t in c) for c in r] for r in rows]
    cell_lines = [[{m for m, _ in c} for c in r] for r in rows]
    flags = []
    alnum = lambda t: " ".join(x for x in t.split() if re.search(r"[A-Za-z0-9]", x))   # noqa: E731
    for n, old, new in fixes:
        if not first < n <= last:
            continue        # header fixes are applied below
        if alnum(old) == alnum(new):
            continue        # only removed junk tokens: code already drops them from cells
        # a fix belongs to the cells of ITS line (the same '3/”' can sit in cells of several rows); the leftmost
        # match first, so identical fixes fill a row left to right; one F over several cells
        # ('3/” 3/” 1/4” -> ¾” ¾” 1¼”') is applied word by word, left to right
        mine = [(i, j) for i, r in enumerate(cells) for j, c in enumerate(r) if n in cell_lines[i][j]]
        hit = next(((i, j) for i, j in mine if re.search(r"(?<!\S)" + re.escape(old) + r"(?!\S)", cells[i][j])), None)
        if hit:
            cells[hit[0]][hit[1]] = replace_word(cells[hit[0]][hit[1]], old, new)
            continue
        olds, news = old.split(), new.split()
        if len(olds) == len(news) > 1:
            todo, k = list(zip(olds, news)), 0
            for i, j in mine:
                while k < len(todo) and re.search(r"(?<!\S)" + re.escape(todo[k][0]) + r"(?!\S)", cells[i][j]):
                    cells[i][j] = replace_word(cells[i][j], *todo[k])
                    k += 1
            if k == len(todo):
                continue
        # a mark the table OCR dropped ('minimum *' -> 'minimum[^*]', the cell reads 'minimum'): the fix's words
        # in ITS line's cells; across the table 'minimum' can be in several rows (ambiguous)
        if alnum(old) != old and alnum(old):
            own = [(i, j) for i, j in mine
                   if re.search(r"(?<!\S)" + re.escape(alnum(old)) + r"(?!\S)", cells[i][j])]
            if len(own) == 1:
                cells[own[0][0]][own[0][1]] = replace_word(cells[own[0][0]][own[0][1]], alnum(old), new)
                continue
        hits = [(i, j) for i, r in enumerate(cells) for j, c in enumerate(r) if old in c]
        if not hits and alnum(old) != old:
            old = alnum(old)
            hits = [(i, j) for i, r in enumerate(cells) for j, c in enumerate(r) if old in c]
        if len(hits) == 1:
            i, j = hits[0]
            cells[i][j] = replace_word(cells[i][j], old, new)
        else:
            flags.append(f"@@FLAG fix not applied in TA table: '{old}' {'not found' if not hits else 'ambiguous'}"
                         + (" (spans several cells: fix each cell's words on their own)" if not hits else ""))
    header = [" ".join(w["text"] for w in g) for g in groups]
    # header tokens without a letter or digit stay out of the column split, but printed units belong in the title
    # ("Interest Rate (%)", "Loan Amount ($)"); rules and bars stay out
    units = [w for w in by_n.get(first, []) if not re.search(r"[A-Za-z0-9]", w["text"])
             and not re.fullmatch(r"[-—–_|=~.,:;·•'\"‘’“”]+", w["text"])]
    if units:
        cols = [sorted(g + [u for u in units if col(u) == i], key=lambda w: w["x"]) for i, g in enumerate(groups)]
        header = [" ".join(w["text"] for w in c) for c in cols]
    for n, old, new in fixes:
        if n == first:
            done = [replace_word(h, old, new) for h in header]
            if done == header and alnum(old) != alnum(new):
                flags.append(f"@@FLAG fix not applied in TA table: header '{old}' spans several columns: "
                             "fix each column title on its own (F per word)")
            header = done
    esc = lambda s: s.replace("|", "\\|").strip()                         # noqa: E731
    md = ["| " + " | ".join(esc(h) for h in header) + " |", "|" + "---|" * len(header)]
    md += ["| " + " | ".join(esc(c) for c in r) + " |" for r in cells]
    return md, flags


def replace_word(t: str, old: str, new: str) -> str:
    """Replace the first WHOLE-word occurrence of old (if any), else the first substring. A plain substring
    replace turns the fix 'gag ->' (delete a junk word) into 'Disengage' -> 'Disene'."""
    m = re.search(r"(?<!\w)" + re.escape(old) + r"(?!\w)", t) if re.match(r"\w", old) and re.search(r"\w$", old) else None
    if m:
        out = t[:m.start()] + new + t[m.end():]
        return re.sub(r"  +", " ", out).strip() if not new else out
    return t.replace(old, new, 1)


def apply_fixes(fixes: list, text: dict, order: list) -> list:
    """F lines, applied in written order. A language model often cites the wrong line number (tolerant
    patching cuts edit errors sharply), so an F whose old text is not on its line moves to the one line
    that has it: first within +-3 lines, then anywhere on the page. Ambiguous or missing -> FLAG."""
    flags = []
    pos = {n: k for k, n in enumerate(order)}
    for n, old, new in fixes:
        if n in text and old in text[n]:
            text[n] = replace_word(text[n], old, new)
            continue
        near = [m for m in order if old in text[m] and n in pos and abs(pos[m] - pos[n]) <= 3]
        hits = near if len(near) == 1 else [m for m in order if old in text[m]]
        if len(hits) == 1 and len(old.strip()) >= 3:      # 1-2 characters are too common to place safely
            text[hits[0]] = replace_word(text[hits[0]], old, new)
            flags.append(f"@@NOTE fix relocated L{n} -> L{hits[0]}: '{old}'")
        else:
            why = "not found" if not hits else ("too short to relocate" if len(hits) == 1 else f"found on {len(hits)} lines")
            flags.append(f"@@FLAG fix not applied on L{n}: '{old}' {why}")
    return flags


def check_ann(a: dict, lines: list) -> list:
    """Annotation lint at render time: stale draft and line numbers that don't exist, which would otherwise
    be ignored silently."""
    flags = []
    have = {l["n"] for l in lines}
    if a["draft"] is None:
        flags.append("@@FLAG no draft hash (copy the '# draft:' line from the draft)")
    elif a["draft"] != draft_hash(lines):
        flags.append(f"@@FLAG stale annotation: made for draft {a['draft']}, draft is now {draft_hash(lines)}")
    refs = [("D", a["drop"]), ("P", a["newpar"]), ("J", a["join"]), ("B", a["bullets"]), ("Q", a["quote"]),
            ("N", a["notes"]), ("K", a["bold"]), ("R", a["repl"]), ("H", set(a["heads"]) - {0}),
            ("A", set(a["add"]) - {0}), ("C", set(a["charts"]) - {0}),
            ("T", {n for nums, _ in a["tables"] for n in nums}), ("X", {n for nums in a["keep"] for n in nums}),
            ("M", {n for nums, after in a["moves"] for n in nums + ([after] if after else [])})]
    for cmd, nums in refs:
        bad = sorted(n for n in nums if n not in have)
        if bad:
            flags.append(f"@@FLAG bad line number in {cmd}: {','.join(map(str, bad))} (page has L1-L{max(have, default=0)})")
    return flags


# ---------------------------------------------------------------- render
def render(slug: str, fm: int, ann_dir: str = "ann") -> str:
    """ann_dir "ann_auto": render code's proposal of a flagged page (to check it before the review)."""
    ann_p = book_dir(slug) / ann_dir / f"{fm:04d}.txt"
    a = parse_ann(ann_p.read_text(encoding="utf-8"))
    meta_p = book_dir(slug) / "meta.yaml"
    meta = (yaml.safe_load(meta_p.read_text(encoding="utf-8")) or {}) if meta_p.exists() else {}
    head = [f"@@PAGE {a['page']}", ""]
    tail = [f"@@FLAG {f}" for f in a["flags"]]
    if a["empty"]:
        return "\n".join(head + ["@@EMPTY"] + tail) + "\n"
    if a["toc"]:
        tail += check_ann(dict(a, fix=[]), ocr_lines(slug, fm))
        kept = []
        if a["keep"]:     # blurbs printed under TOC entries: book text, never dropped
            text = {l["n"]: l["text"] for l in ocr_lines(slug, fm)}
            tail += apply_fixes(a["fix"], text, list(text))
            for nums in a["keep"]:
                kept += [join_lines([text[n] for n in nums if n in text], slug), ""]
        return "\n".join(head + ["@@TOC"] + a["toc"] + [""] + kept + tail) + "\n"

    lines = ocr_lines(slug, fm)
    # slash fractions the OCR read with confidence: printed with a slash; a glyph misread as "3/4" gets a low
    # confidence, so it does not count as printed
    ocr_fracs = set()
    tsv_p = book_dir(slug) / "ocr" / f"{fm:04d}.tsv"
    for w in (parse_tsv(tsv_p.read_text(encoding="utf-8"))[0] if tsv_p.exists() else []):
        if w["conf"] >= 80:
            ocr_fracs.update(f"{int(m.group(1))}/{int(m.group(2))}"
                             for m in re.finditer(r"(?<![\d/])([1-9]\d?)/(\d{1,2})(?![\d/])", w["text"]))
    tail += check_ann(a, lines)
    last_at = {}                                   # several moves to one target keep their written order
    for nums, after in a["moves"]:
        moving = [l for l in lines if l["n"] in nums]
        rest = [l for l in lines if l["n"] not in nums]
        anchor = last_at.get(after, after)
        pos = (0 if anchor == 0 else next((k + 1 for k, l in enumerate(rest) if l["n"] == anchor), None))
        if moving:
            last_at[after] = moving[-1]["n"]
        if moving and pos is not None:
            lines = rest[:pos] + moving + rest[pos:]
        else:
            tail.append(f"@@FLAG move not applied: M {nums[0]}-{nums[-1]} > {after}")
    text = {l["n"]: a["repl"].get(l["n"], l["text"]) for l in lines}
    tail += apply_fixes(a["fix"], text, [l["n"] for l in lines])
    label_starts = set()
    # caption regions: printed bold caps lead-in on the first line
    labels = region_labels(slug, fm)
    # labels inside a drawing: one label per line; a lowercase line continues the label above
    # ("Valve head" / "margin")
    label_starts = {l["n"] for l in lines if labels.get(l["block"]) == "figure_text"
                    and re.match(r"[A-Z0-9]", text[l["n"]].strip())}
    firsts = {}
    for l in lines:
        firsts.setdefault(l["block"], l["n"])
    for b, n in firsts.items():
        if labels.get(b) in ("figure_title", "vision_footnote") and not STEP_RE.match(text[n]):
            text[n] = bold_lead(text[n])
    auto_bullets = set()
    # 2+ lines on the page that start with a bullet-glyph reading are list items, if each starts
    cand = []    # a region or follows a finished sentence (items wrap, and the layout model often gives each
    prev = None  # item its own region: "© The cord ...", "e Moving parts ...")
    glyphs = []
    for l in lines:
        if l["n"] in a["drop"]:
            continue     # a dropped junk line (show-through) before an item doesn't hide the item
        starts = prev is None or prev["block"] != l["block"] or re.search(r"[.!?:)]\s*$", text[prev["n"]])
        after_glyph = prev is not None and LONE_GLYPH_RE.fullmatch(text[prev["n"]]) \
            and not LONE_GLYPH_RE.fullmatch(text[l["n"]])
        if after_glyph or starts and (BULLET_RE.match(text[l["n"]])
                                      or BULLET_LC_RE.match(text[l["n"]])):
            cand.append(l["n"])
            if after_glyph:
                glyphs.append(prev["n"])
        prev = l
    if len(cand) >= 2:
        auto_bullets.update(cand)
        a["drop"].update(glyphs)     # the lone glyph line itself is no text
    else:   # an arrow glyph is never text: a lone "> Visit the show" would render as a blockquote
        auto_bullets.update(n for n in cand if re.match(r"(?:[»▶>]|p[>»])(?:\s|(?=[A-Z]))", text[n]))
    for first, last in a["autotables"]:
        grid, fl = auto_table(slug, fm, first, last, a["fix"])
        tail += fl
        if grid:
            a["tables"].append((list(range(first, last + 1)), grid))
    table_at = {nums[0]: rows for nums, rows in a["tables"]}
    table_lines = {n for nums, _ in a["tables"] for n in nums}
    head_extra = {n for _, (_, _, more) in a["heads"].items() for n in more}

    # Index pages (most lines end with page numbers): one entry per line. OCR groups a column into one
    # paragraph; a line indented more than 3 line heights past its column's left edge continues the entry
    # above (hanging indent) and so does a line after "See also", ",", ";" or a hyphen; any other line
    # starts an entry. Index pages measured 0.80-0.93 of lines ending in a page number, a credits page 0.54,
    # text pages < 0.2; "See ..." cross-references count as index lines (without them an index measured
    # 0.55-0.69)
    entry_starts = set()
    if "x" in (lines[0] if lines else {}):
        kept = [l for l in lines if l["n"] not in a["drop"] and l["n"] not in table_lines and text[l["n"]].strip()]
        refs = sum(1 for l in kept if re.search(r"\d+(?:[-–]\d+)?[.,;)]?$|\bSee(?: also)?\b", text[l["n"]].strip()))
        # an index with many category heads ("Beef", "Chicken") and wrapped entries measures 0.49-0.54: there
        # the alphabet letter heads ("A", "B", in order) decide, and only blocks that look like index columns
        # (>= 0.4 lines ending in a page number) are split, because an index page can carry photo credits too
        # (credit blocks measured 0.00-0.33, index blocks 0.40-1.00)
        letters = [text[l["n"]].strip() for l in kept if re.fullmatch(r"[A-Z]", text[l["n"]].strip())]
        abc = any(x < y for x, y in zip(letters, letters[1:]))
        index_blocks = None                               # None = every block (page-level index)
        if len(kept) >= 15 and refs < 0.7 * len(kept) and refs >= 0.4 * len(kept) and abc:
            per = {}
            for l in kept:
                c = per.setdefault(l["block"], [0, 0])
                c[0] += 1
                c[1] += bool(re.search(r"\d+(?:[-–]\d+)?[.,;)]?$|\bSee(?: also)?\b", text[l["n"]].strip())
                             or re.fullmatch(r"[A-Z]", text[l["n"]].strip()))
            index_blocks = {b for b, (n, r) in per.items() if r >= 0.4 * n}
        # a dense plant index with long wrapped Latin names measures 0.66-0.72, and OCR can miss its letter
        # heads: a dense page (>= 60 lines) at >= 0.6 is an index too
        if len(kept) >= 15 and (refs >= 0.7 * len(kept) or index_blocks
                                or (len(kept) >= 60 and refs >= 0.6 * len(kept))):
            kept = [l for l in kept if index_blocks is None or l["block"] in index_blocks]
            left = {}
            for l in kept:
                left[l["block"]] = min(left.get(l["block"], l["x"]), l["x"])
            prev_t = ""
            for l in kept:
                t = text[l["n"]].strip()
                # an open bracket continues too: "Cape plumbago (Plumbago" / "auriculata), 82, 252"
                if (l["x"] - left[l["block"]] <= 3 * l["h"] and not re.match(r"[\d–-]", t)
                        and not re.search(r"(?:\bSee(?: also)?|[,;\-–—])$", prev_t)
                        and prev_t.count("(") <= prev_t.count(")")):
                    entry_starts.add(l["n"])
                prev_t = t

    blocks = []          # (kind, payload)
    explicit = set()     # id() of paragraphs a P command or an index entry started
    in_figure = set()    # id() of paragraphs that start in a drawing's label region
    para, kind = [], None

    def flush():
        nonlocal para, kind
        if para:
            blocks.append((kind or "p", para))
        para, kind = [], None

    prev_key = None
    for l in lines:
        n = l["n"]
        key = (l["block"], l["par"])
        if n in table_at:
            flush()
            blocks.append(("table", table_at[n]))
        # a line that is both dropped and made a heading is the heading ('D 1' + 'H2 1 = Index'); without it
        # the text that follows would run on inside the section before
        if (n in a["drop"] and n not in a["heads"]) or n in table_lines or n in head_extra:
            prev_key = key if n not in a["drop"] else prev_key
            for extra in a["add"].get(n, []):
                flush()
                blocks.append(add_block(extra))
            for ch in a["charts"].get(n, []):
                flush()
                blocks.append(("chart", ch))
            continue
        t = text[n].strip()
        if n in a["heads"]:
            flush()
            lvl, override, more = a["heads"][n]
            htxt = override or title_case(" ".join([t] + [text[m].strip() for m in more]))
            blocks.append(("h", "#" * lvl + " " + htxt.lstrip("# ")))
        elif n in a["notes"]:
            m = FN_DEF_RE.match(t)
            if m:
                flush()
                mark = SYM.get(m.group(1), m.group(1))
                kind, para = "note", [f"[^{mark}]: {t[m.end():]}"]
            elif kind != "note":
                # an N line whose mark the reader lost ('Go to www.example.com/tools...', the '*' not read) is
                # still a note, never glued to the paragraph above
                flush()
                kind, para = "note", [f"[^s1]: {t}"]
            else:
                para.append(t)                          # continuation of a note
                kind = kind or "note"
        else:
            if n in a["join"] and not para and blocks and blocks[-1][0] == "p":
                kind, para = "p", list(blocks.pop()[1])   # J after an A line continues that paragraph
            new_par = (prev_key is not None and key != prev_key and n not in a["join"]) or n in a["newpar"] \
                or ((n in entry_starts or n in label_starts) and n not in a["join"])
            is_bullet = n in a["bullets"] or n in auto_bullets
            is_list = bool(LIST_START_RE.match(t)) and n not in a["join"]
            is_quote = n in a["quote"]
            label = n in a["bold"]              # a bold label line is always its own line
            if new_par or is_bullet or is_list or label or kind == "note" or (is_quote != (kind == "quote") and para):
                flush()
            if is_bullet:
                t = "- " + BULLET_LC_RE.sub("", BULLET_RE.sub("", t))
            if n in a["bold"]:
                # a line that already carries bold is not wrapped twice ('****GENISTA TINCTORIA** (continued)**'):
                # its own marks go, the whole line is the label
                t = f"**{t.replace('**', '')}**"
            if not para:
                kind = "quote" if is_quote else "p"
                if labels.get(l["block"]) == "figure_text":
                    in_figure.add(id(para))             # a drawing's labels: body text never joins onto them
                if n in a["newpar"] or n in entry_starts or n in label_starts:
                    explicit.add(id(para))              # a P / an index entry: never re-joined below
            para.append(t)
            if label and not is_quote:
                flush()
        prev_key = key
        for extra in a["add"].get(n, []):
            flush()
            blocks.append(add_block(extra))
        for ch in a["charts"].get(n, []):
            flush()
            blocks.append(("chart", ch))
    flush()
    for extra in a["add"].get(0, [])[::-1]:
        blocks.insert(0, add_block(extra))
    for ch in a["charts"].get(0, [])[::-1]:
        blocks.insert(0, ("chart", ch))
    if 0 in a["heads"]:
        lvl, override, _ = a["heads"][0]
        blocks.insert(0, ("h", "#" * lvl + " " + (override or "").lstrip("# ")))

    # A paragraph that ends mid-sentence followed by one that starts lowercase is one paragraph
    # that OCR split at a column break.
    merged, fig = [], []     # fig[i]: merged[i] starts in a drawing's label region
    for k, payload in blocks:
        # (not onto a drawing's label paragraph: in 'Butt joint Mitre joint Coped joint' + 'supplies such as...'
        # the body text after a drawing continues the previous page, not the legend; a label that runs on in the
        # next label line or a short fragment still joins: 'Madonna' / 'lily', 'Footing (at connection' /
        # 'with house)')
        here = id(payload) in in_figure
        if (k in ("p", "quote") and merged and merged[-1][0] == k and id(payload) not in explicit
                and (not fig[-1] or here or len(" ".join(payload).split()) <= 4
                     or len(" ".join(merged[-1][1]).split()) > 6)       # callout prose in a figure region joins
                and re.search(r"[A-Za-z,;-]$", " ".join(merged[-1][1]).rstrip())
                and re.match(r"[a-z]", " ".join(payload).lstrip())
                and not " ".join(payload).lstrip().startswith(("- ", "e ", "o "))):
            merged[-1] = (k, merged[-1][1] + payload)
        else:
            merged.append((k, payload))
            fig.append(here)
    blocks = merged
    out = []
    step_bold = meta.get("step_style") == "bold"
    label = None
    for i, (k, payload) in enumerate(blocks):
        if k == "h":
            out += [payload, ""]
        elif k == "table":
            out += payload + [""]
        elif k == "chart":
            c = payload if payload.startswith(">") else "> " + payload
            out += [c, ""]
        elif k == "quote":
            q = join_lines(payload, slug).strip()
            if BOX_ALONE_RE.fullmatch(q) and i + 1 < len(blocks) and blocks[i + 1][0] == "quote":
                label = q                                # printed on its own line: it leads the box text below
                continue
            if label:
                out += [f"> **{label}** {q}", ""]
                label = None
            else:
                out += ["> " + box_lead(q), ""]
        else:
            para = join_lines(payload, slug)
            para = PIPE_I_RE.sub(pipe_or_i, para)      # OCR "|" = the word "I" (not a separator)
            if step_bold:                                # book style "1. **Remove the Sod.** text" (meta step_style)
                para = step_caption(para)
            if para.startswith("#"):
                para = "\\" + para                      # "#1 BESTSELLER" is text, not a heading
            if para.startswith("- ") and len(out) >= 2 and out[-2].startswith("- ") and out[-1] == "":
                out.pop()                              # keep bullet lists tight
            out += [para, ""]
    out = [glyph_fractions(ln, ocr_fracs) for ln in out]
    # feet/inch marks after a number in ONE form: OCR gives 4’-6’ next to 1½'-2' and 1’’ for 1″
    out = [re.sub(r"(?<=[\d½¼¾⅛⅜⅝⅞⅓⅔₀-₉])(?:’’|''|’')", '"', ln) for ln in out]
    out = [re.sub(r"(?<=[\d½¼¾⅛⅜⅝⅞⅓⅔₀-₉])’(?!’)", "'", ln) for ln in out]
    # capital I read as a bar ("| am making...", "What should | do?", "|'m"), common in OCR output; a stray |
    # also breaks Markdown tables. Table rows are never touched.
    out = [ln if ln.startswith("|") else
           re.sub(r"(^|[\s“\"‘(*>])\|(?=\s+[a-z]|['’][a-z])", r"\1I", ln) for ln in out]
    out = unmerge_index_rows(out)
    # item marks a legend explains ("Those marked with * can be clipped; ** tolerate part shade") are printed
    # text, not Markdown: left as they are, '**Cryptomeria' breaks bold and '* ** × Cupressocyparis' is a bullet
    if any(re.search(r"marked with (an )?(\*|asterisk)", ln, re.I) for ln in out):
        out = [ln if re.match(r"(?:> |- )?\*\*[^*]+\*\*", ln) else      # a bold label stays bold
               re.sub(r"^((?:> |- )?)((?:\*{1,3} ?)+)(?=[A-Z×])",
                      lambda m: m.group(1) + m.group(2).replace("*", "\\*"), ln) for ln in out]
        # the legend's own marks ('those marked with ** tolerate part shade')
        out = [re.sub(r"(?i)(marked with (?:an? )?)(\*{1,4})(?!\*)",
                      lambda m: m.group(1) + m.group(2).replace("*", "\\*"), ln) for ln in out]
    return "\n".join(head + out + tail).rstrip() + "\n"


INDEX_ROW_SPLIT_RE = re.compile(r"(?<=\d)[,.]?\s+(?!See\b)(?=[A-Z][a-z])")
INDEX_ENTRY_RE = re.compile(r"[A-Z][^\d]*?\s\d{1,3}(?:\s*[,–-]\s*\d{1,3})*")    # 'Allium spp. 24, 49'


def unmerge_index_rows(out: list) -> list:
    """An index page read across its columns ('Abelia spp. 77 Artemesia dracunculus 51 Calycanthus floridus 85'):
    when at least 5 plain lines, and a quarter of the page's plain lines, are 2+ entries that are each
    'Name page(s)' (addresses, ZIP codes and numbered clauses are not), each entry gets its own line; rows with
    the same number of entries are read back column by column (the printed order)."""
    plain = [i for i, ln in enumerate(out) if ln and not ln.startswith(("#", "|", ">", "- ", "[", "@@"))]
    rows = [i for i in plain if INDEX_ROW_SPLIT_RE.search(out[i])
            and all(INDEX_ENTRY_RE.fullmatch(e) for e in INDEX_ROW_SPLIT_RE.split(out[i]))]
    if len(rows) < 5 or len(rows) < 0.25 * len(plain):
        return out
    parts = {i: INDEX_ROW_SPLIT_RE.split(out[i]) for i in rows}
    width = {len(p) for p in parts.values()}
    new = []
    if len(width) == 1 and len(rows) == len(plain):     # the whole page is one grid: column by column
        for i, ln in enumerate(out):
            if i == rows[0]:
                for e in (parts[r][c] for c in range(len(parts[i])) for r in rows):
                    new += [e, ""]
            elif not (i in parts or (ln == "" and i - 1 in parts)):
                new.append(ln)
        return new
    for i, ln in enumerate(out):                        # else each row split where it stands
        new += [x for e in parts[i] for x in (e, "")][:-1] if i in parts else [ln]
    return new
