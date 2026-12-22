"""Check hints for annotators: where a second, independent OCR (PP-OCRv6, work/<slug>/witness/NNNN.json)
reads a draft line differently, and where a printed fraction was probably misread.

Never changes text: the hints become `# check` lines in the draft; the agent looks at the image and fixes
with F only if the page agrees. On hand-checked pages the witness flagged 66% of Tesseract's wrong words
with 57% precision (about 12 per page, running heads and noise included).
"""
import difflib
import json
import re

from .vocabulary import book_words
from .workspace import book_dir

# Tesseract has no reading for ¼ ½ ¾ on scanned pages (0 of 50 measured): they come out as these
FRACTION_RE = re.compile(r"(?<![\w/])(?:Y[%24]|[1-9]?%|[1-9]Y[24]|1/[248](?=\s?-?(?:in|inch|cup|tsp|tbsp|teaspoon|tablespoon|ft|lb))"
                         r"|(?:34|14|12)(?=-?\s?(?:in\.|inch|-inch|cup|teaspoon|tablespoon)))(?![\w%])")
MAX_HINTS = 30


def norm(w: str) -> str:
    return w.replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"')


def tokens(text: str) -> list:
    return [t for t in text.split() if re.search(r"[A-Za-z0-9½¼¾]", t)]


def witness_lines(slug: str, fm: int):
    p = book_dir(slug) / "witness" / f"{fm:04d}.json"
    return json.loads(p.read_text(encoding="utf-8"))["lines"] if p.exists() else None


def overlap(a0, a1, b0, b1):
    return max(0, min(a1, b1) - max(a0, b0))


def hints(slug: str, fm: int, lines: list) -> list:
    """lines: draft lines (n, text, x, x1, y, y1). Returns '# check' strings."""
    out = []
    for l in lines:
        for m in FRACTION_RE.finditer(l["text"]):
            out.append(f"# check L{l['n']:03d}: '{m.group(0)}' may be a printed fraction (¼ ½ ¾): look at the image")
    wl = witness_lines(slug, fm)
    if wl:
        vocab = book_words(slug)[0]
        for l in lines:
            if "x1" not in l:
                continue
            h = max(1, l["y1"] - l["y"])
            # witness lines on the same text row and overlapping horizontally, left to right
            same = sorted((w for w in wl if overlap(l["y"], l["y1"], w["box"][1], w["box"][3]) > 0.5 * h
                           and overlap(l["x"], l["x1"], w["box"][0], w["box"][2]) > 0), key=lambda w: w["box"][0])
            if not same:
                continue
            a = tokens(l["text"])
            b = tokens(" ".join(w["text"] for w in same))
            sm = difflib.SequenceMatcher(None, [norm(t) for t in a], [norm(t) for t in b], autojunk=False)
            for op, i1, i2, j1, j2 in sm.get_opcodes():
                if op != "replace":
                    continue        # a word only one engine saw is mostly a boundary/crop effect: too noisy
                ta, tb = " ".join(a[i1:i2]), " ".join(b[j1:j2])
                ka, kb = re.sub(r"\W", "", ta).lower(), re.sub(r"\W", "", tb).lower()
                if ka == kb or ka.replace("0", "o") == kb.replace("0", "o"):
                    continue        # spacing / punctuation / O-vs-0 only: the witness is noisy there
                wa, wb = re.findall(r"[a-z]+", ta.lower()), re.findall(r"[a-z]+", tb.lower())
                if wa and all(w in vocab for w in wa) and not all(w in vocab for w in wb):
                    continue        # Tesseract has real words, the witness doesn't ("LIABILITY" vs "LlABILITY")
                out.append(f"# check L{l['n']:03d}: '{ta}' (2nd OCR: '{tb}')")
    seen, uniq = set(), []
    for h in out:
        if h not in seen:
            seen.add(h)
            uniq.append(h)
    return uniq[:MAX_HINTS]
