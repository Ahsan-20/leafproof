"""Words: is a line-end hyphen a word split ("busi-" / "ness") or a printed compound ("marked-" / "up")?

Two sources decide: the book's own text (words and compounds that Tesseract read in the middle of a line, never
a line-end fragment) and an English frequency list (wordfreq). The vocabulary is per book, so the result never
depends on which other books are in the workspace.
"""
import re
from functools import lru_cache

from wordfreq import zipf_frequency

from .workspace import book_dir

KEEP_HYPHEN_PREFIXES = {"self", "well", "ill", "half", "cross", "all"}


@lru_cache(maxsize=4)
def book_words(slug: str) -> tuple:
    """(words, hyphenated compounds) of one book, from the OCR text of its pages."""
    words, compounds = set(), set()
    for f in (book_dir(slug) / "ocr").glob("*.txt"):
        if f.name.endswith(".strips.txt"):
            continue
        split = False
        for ln in f.read_text(encoding="utf-8").lower().replace("’", "'").splitlines():
            toks = ln.split()
            if not toks:
                continue
            inner = toks[1 if split else 0:-1]               # the last token may be a fragment, and then the next first
            split = toks[-1].endswith("-")
            for tok in inner:
                compounds.update(re.findall(r"^[a-z]+-[a-z]+$", tok.strip(".,;:!?\"'()")))
                if "-" not in tok:
                    words.update(re.findall(r"[a-z]+", tok))
    return words, compounds


def english_word(w: str, at_least: float = 2.0) -> bool:
    """A real English word: Zipf frequency >= 2.0 ('mountainous' 3.4; the glued 'selfcontrol' 1.5, 'markedup' 0)."""
    return zipf_frequency(w, "en") >= at_least


def keep_hyphen(head: str, tail: str, slug: str) -> bool:
    """Line-end hyphen 'head-' + 'tail': True = printed compound (keep it), False = word split (join it)."""
    words, compounds = book_words(slug)
    h, tl = head.lower(), tail.lower()
    if f"{h}-{tl}" in compounds:
        return True                                           # printed as a compound elsewhere in the book
    if (h + tl) in words or english_word(h + tl):
        return False                                          # busi- ness -> business
    if h in KEEP_HYPHEN_PREFIXES:
        return True
    # two whole words whose join is no word: worm- driven -> worm-driven
    return all(len(w) > 2 and (w in words or english_word(w, 3.0)) for w in (h, tl))


def join_lines(texts: list, slug: str) -> str:
    """OCR lines -> one paragraph, with line-end hyphens resolved."""
    out = ""
    for t in texts:
        t = t.strip()
        if not t:
            continue
        if out.endswith("-") and not out.endswith("--") and t[:1].isalpha():
            head = re.search(r"([A-Za-z]+)-$", out)
            tail = re.match(r"([A-Za-z]+)", t)
            # "not-yet-" / "boring", "20-" / "inch", "½-" / "inch": the hyphen is printed
            keep = re.search(r"([A-Za-z]+-[A-Za-z]+|[\d½¼¾⅛⅜⅝⅞⅓⅔])-$", out) is not None
            if head and tail and re.match(r"[A-Za-z]+-[A-Za-z]", t) and \
                    (joined := (head.group(1) + tail.group(1)).lower()) not in book_words(slug)[0] \
                    and not english_word(joined, 3.0):
                keep = True                                   # "back-" / "to-back" (but "deci-" / "sion-making" joins)
            if keep or (head and tail and (not t[:1].islower()
                                           or keep_hyphen(head.group(1), tail.group(1), slug))):
                out = out + t
            else:
                out = out[:-1] + t
        else:
            out = (out + " " + t) if out else t
    return out
