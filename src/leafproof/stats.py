"""`leafproof stats`: did the review earn its cost? What reviewers changed, per reason a page was flagged for.

Triage sends a few unflagged pages to review at random. That sample is the only honest measure of what triage
misses, and the baseline for every flag reason: a reason whose pages need a big change no more often than the random
sample costs a review and finds nothing.

How big a reviewer's change was is read from the commands added to code's proposal:
    major    text added, replaced or moved, a table, a note, a chart, 3+ word fixes, or a changed number
    minor    one or two word fixes
    drop     only junk or a running head removed
    format   only headings, labels, boxes, joins or the page number
    none     the proposal was right
"""
import json
import re
from collections import Counter, defaultdict

from .workspace import book_dir

SEVERITY = ("none", "format", "drop", "minor", "major")
FRACTIONS = "¼½¾⅛⅜⅝⅞⅓⅔"
COMMAND_RE = re.compile(r"(@@PAGE|TA|[A-Z]\d?)")
MIN_PAGES = 15              # a reason seen alone on fewer pages than this is not judged


def severity(added: list) -> str:
    cmds = Counter(m.group(1) for ln in added if (m := COMMAND_RE.match(ln)))
    fixes = [m.groups() for ln in added if (m := re.match(r"F \d+: (.*?) ->\s?(.*)$", ln))]
    number = any(re.sub(r"\D", "", a) != re.sub(r"\D", "", b) or "[^" in b or re.search(f"[{FRACTIONS}]", a + b)
                 for a, b in fixes)
    if number or cmds["F"] >= 3 or any(cmds[c] for c in ("A", "R", "M", "E", "TA", "T", "N", "C")):
        return "major"
    if cmds["F"]:
        return "minor"
    if cmds["D"]:
        return "drop"
    return "format" if cmds else "none"


def reason_name(why: str) -> str:
    """'TOC entry starts here, no heading matches: ...' -> 'TOC entry starts here'."""
    if "check hint" in why:
        return "check hints"
    return re.split(r"[:,(]", why)[0].strip()


def wilson(k: int, n: int, z: float = 1.96) -> str:
    """95% range of the rate k/n: a sample of 25 pages says little, and this shows how little."""
    p, den = k / n, 1 + z * z / n
    c, h = p + z * z / (2 * n), z * ((p * (1 - p) + z * z / (4 * n)) / n) ** 0.5
    return f"{100 * max(0.0, (c - h) / den):.0f}-{100 * min(1.0, (c + h) / den):.0f}%"


def share(k: int, n: int) -> str:
    return f"{100 * k / n:.0f}%" if n else "-"


def report(slugs: list) -> None:
    rows = []
    for s in slugs:
        log = json.loads((book_dir(s) / "tasks" / "review_log.json").read_text(encoding="utf-8"))["pages"]
        rows += [(s, severity(p["added"]), {reason_name(w) for w in p["why"]}) for p in log.values()]
    if not rows:
        print("no reviewed pages yet")
        return
    print("What reviewers changed (share of reviewed pages)")
    print(f"  {'book':42}{'pages':>6}" + "".join(f"{x:>8}" for x in SEVERITY))
    for s in dict.fromkeys(r[0] for r in rows):
        c = Counter(r[1] for r in rows if r[0] == s)
        print(f"  {s:42}{sum(c.values()):>6}" + "".join(f"{share(c[x], sum(c.values())):>8}" for x in SEVERITY))

    base = [sev for _, sev, why in rows if any(w.startswith("random sample") for w in why)]
    base_rate = None
    print("\nBaseline: pages nobody flagged, picked at random")
    if base:
        k = base.count("major")
        base_rate = k / len(base)
        print(f"  {k} of {len(base)} needed a major change ({share(k, len(base))}, 95% range {wilson(k, len(base))})")
    else:
        print("  none reviewed yet")

    per, alone = defaultdict(Counter), defaultdict(Counter)
    for _, sev, why in rows:
        for w in why:
            per[w][sev] += 1
        if len(why) == 1:
            alone[next(iter(why))][sev] += 1
    print("\nFlag reasons: how often a page with that reason needed a major change")
    print(f"  {'reason':42}{'pages':>6}{'major':>8}{'alone':>8}{'major':>8}")
    for w, c in sorted(per.items(), key=lambda x: -sum(x[1].values())):
        if w.startswith("random sample"):
            continue
        n, k = sum(c.values()), sum(alone[w].values())
        idle = base_rate is not None and k >= MIN_PAGES and alone[w]["major"] / k <= base_rate + 0.02
        print(f"  {w[:41]:42}{n:>6}{share(c['major'], n):>8}{k:>8}{share(alone[w]['major'], k):>8}"
              + ("   no better than random" if idle else ""))
