"""Everything around the page review: the reviewers' tasks, their self-check, what is still open afterwards.

Reads annotations, ann_auto/, md/, triage.json, verify.json and report.json of a book in work/<book>/; writes the
task files, review.json / recheck.json and review_log.json under tasks/, and the view_s/ images.
"""
import json
import re
from collections import Counter

from PIL import Image
from rapidfuzz import fuzz

from .annotations import parse_ann, render
from .assemble import title_score
from .draft import ocr_lines
from .page_check import bare, load_seen, mark_seen, scan_page, toc_rows
from .verify import page_why, verify_ctx
from .workspace import book_dir, book_meta, manifest, out_md, root

REVIEW_EDGE = 1200      # long edge of the reviewer's image (view_s/), scaled down from view/
REVIEW_BATCH = 8
LINT_FLAGS = ("stale annotation", "no draft hash", "bad line number", "fix not applied", "move not applied",
              "unparsed annotation line")


# ---------------------------------------------------------------- tasks
def small_views(slug: str, pages: list, edge: int = REVIEW_EDGE) -> None:
    """view_s/NNNN.png: the full-page view (view/, 1568 px) scaled to `edge` px for reviewers. Image tokens grow
    with width x height, so 1200 px costs ~60% of 1568 px."""
    d = book_dir(slug)
    (d / "view_s").mkdir(exist_ok=True)
    for fm in pages:
        src, dst = d / "view" / f"{fm:04d}.png", d / "view_s" / f"{fm:04d}.png"
        if dst.exists() or not src.exists():
            continue
        im = Image.open(src)
        k = edge / max(im.size)
        (im.resize((round(im.width * k), round(im.height * k)), Image.LANCZOS) if k < 1 else im).save(dst)


def review_plan(slug: str, reasons: dict, recheck: bool = False) -> list:
    """One reviewer task per 8 pages: tasks/<r1>.txt (first review) or tasks/<k1>.txt (recheck: the page has its
    annotation, only the reasons still open are settled). The plan itself is tasks/review.json / recheck.json."""
    d, pages, plan = book_dir(slug), sorted(reasons), []
    tasks = d / "tasks"
    tasks.mkdir(exist_ok=True)
    kind = "k" if recheck else "r"
    for f in tasks.glob(f"{kind}[0-9]*.txt"):
        f.unlink()
    goal = (f"Objective: these pages already have an annotation in work/{slug}/ann/ (a reviewer's or code's). Look at "
            f"each page image, settle every reason below and edit that annotation file; keep what is right. Delete a line "# auto: ...": the "
            f"page is reviewed now.\n"
            f"Pages and what is still open on each:\n") if recheck else \
           (f"Objective: one final annotation file per page in work/{slug}/ann/, made after looking at each page "
            f"image; start from code's proposal in work/{slug}/ann_auto/.\nPages and why code flagged each:\n")
    for n, k in enumerate(range(0, len(pages), REVIEW_BATCH), 1):
        b = pages[k:k + REVIEW_BATCH]
        nums = ",".join(map(str, b))
        (tasks / f"{kind}{n}.txt").write_text(
            f"Review pages of book '{slug}'. Workspace: {root().as_posix()}\nBook folder: work/{slug}/ "
            f"(brief: work/{slug}/brief.md)\n" + goal
            + "".join(f"- {p:04d}: {'; '.join(reasons[p])}\n" for p in b)
            + f"When all pages are written, check your result: leafproof check {slug} --pages {nums}\n",
            encoding="utf-8")
        plan.append({"name": f"{slug}/{kind}{n}", "book": slug, "pages": nums})
    small_views(slug, pages)
    (tasks / ("recheck.json" if recheck else "review.json")).write_text(json.dumps(plan, indent=1), encoding="utf-8")
    return plan


def open_tasks(slug: str, recheck: bool = False) -> list:
    """The tasks still to do. A first-review task is done when all its pages have an annotation."""
    p = book_dir(slug) / "tasks" / ("recheck.json" if recheck else "review.json")
    plan = json.loads(p.read_text(encoding="utf-8")) if p.exists() else []
    ann = book_dir(slug) / "ann"
    return [e for e in plan if recheck or not all((ann / f"{int(x):04d}.txt").exists() for x in e["pages"].split(","))]


def review_log(slug: str) -> dict:
    """What the reviewer changed against code's proposal, per page and per command (tasks/review_log.json):
    the data to tune triage with (which reasons led to real fixes), at no agent cost."""
    d = book_dir(slug)
    tri = json.loads((d / "tasks" / "triage.json").read_text(encoding="utf-8"))
    pages, per_reason = {}, {}
    for fm in tri["flagged"]:
        a_p, p_p = d / "ann" / f"{fm:04d}.txt", d / "ann_auto" / f"{fm:04d}.txt"
        if not a_p.exists() or not p_p.exists():
            continue
        keep = lambda t: [ln.strip() for ln in t.splitlines() if ln.strip() and not ln.startswith("#")]  # noqa: E731
        final, prop = keep(a_p.read_text(encoding="utf-8")), keep(p_p.read_text(encoding="utf-8"))
        added = [ln for ln in final if ln not in prop]
        removed = [ln for ln in prop if ln not in final]
        cmds = Counter(re.match(r"(@@PAGE|TA|[A-Z]\d?)", ln).group(1) for ln in added if re.match(r"(@@PAGE|TA|[A-Z]\d?)", ln))
        changed = bool(added or removed)
        pages[fm] = {"why": tri["verdict"][str(fm)]["why"], "changed": changed, "added": added, "removed": removed,
                     "commands": dict(cmds), "flags": parse_ann(a_p.read_text(encoding="utf-8"))["flags"]}
        for r in {w.split(":")[0] if "hint" not in w else "check hints" for w in pages[fm]["why"]}:
            s = per_reason.setdefault(r, {"pages": 0, "changed": 0})
            s["pages"] += 1
            s["changed"] += changed
    res = {"pages": {str(k): v for k, v in pages.items()}, "per_reason": per_reason,
           "commands": dict(sum((Counter(v["commands"]) for v in pages.values()), Counter()))}
    (d / "tasks" / "review_log.json").write_text(json.dumps(res, indent=1, ensure_ascii=False), encoding="utf-8")
    return res


# ---------------------------------------------------------------- checks
def lint(slug, pages=None):
    """Mechanical problems in annotation files, found by rendering them: {fm: [problem, ...]}. R/A lines
    retyping > 40 words on a page are flagged too: on step-photo pages the reading order is fixed with M
    (move lines), never by retyping, which could change words unnoticed."""
    d = book_dir(slug)
    out = {}
    for fm in sorted(pages or []):                    # a page asked for but never written is a problem too
        if not (d / "ann" / f"{fm:04d}.txt").exists():
            out[fm] = ["no annotation file written"]
    for f in sorted(d.glob("ann/*.txt")):
        fm = int(f.stem)
        if pages and fm not in pages:
            continue
        # a table cell fix that does not land leaves only a small OCR typo in that cell (columns and content are
        # built by code): not worth another review
        probs = [ln[7:] for ln in render(slug, fm).splitlines()
                 if ln.startswith("@@FLAG") and any(k in ln for k in LINT_FLAGS) and "in TA table" not in ln]
        a = parse_ann(f.read_text(encoding="utf-8"))
        typed = sum(len(re.findall(r"\w+", t)) for t in a["repl"].values()) + \
            sum(len(re.findall(r"\w+", t)) for ts in a["add"].values() for t in ts)
        if typed > 40:
            probs.append(f"{typed} words retyped in R/A lines: use M to move OCR lines and F for words")
        # TA builds the grid from the draft's words: an R or A inside its range is silently ignored, so retyped
        # table rows would leave the misreads in place
        for t0, t1 in a["autotables"]:
            inside = sorted([n for n in a["repl"] if t0 <= n <= t1] + [n for n in a["add"] if t0 <= n < t1])
            if inside:
                probs.append(f"R/A on line(s) {','.join(map(str, inside))} inside TA {t0}-{t1} are ignored "
                             f"(TA builds the table from the draft): fix each cell word with F instead")
        if a["toc"]:                # printed sub-topic items ("• Gaining Attic Access • ...") are TOC rows too
            # only lines without a page number or dot leader: bulleted entries WITH pages are ordinary rows
            # (a few such lines among many bullets are wrapped entries; a sub-topic list has no pages at all)
            bul = re.compile(r"(?:^|\s)[•·©¢®]\s*(?=[A-Z])")
            ol = ocr_lines(slug, fm)
            items = sum(len(bul.findall(l["text"])) for l in ol if not re.search(r"\d\s*$|\.{3,}|(?:\. ){3,}", l["text"]))
            if items < 0.5 * sum(len(bul.findall(l["text"])) for l in ol):
                items = 0
            no_page = sum(1 for r in a["toc"] if r.startswith("|") and not re.search(r"\|\s*-+\s*\|", r)
                          and re.search(r"\|\s*\|\s*$", r))
            if items >= 3 and no_page < 0.5 * items:
                probs.append(f"TOC: {items} printed sub-topic items (•) but {no_page} rows without a page: "
                             "write every sub-topic as its own row, with an empty page")
        if probs:
            out[fm] = probs
    return out


def open_verify(slug, fm, why, seen, raw=None):
    """The verify reasons of a page that still need eyes ('' = none). seen: a reviewer looked at this page's
    image (flagged page, or the reviewer running the check): styling/layout-only reasons are dropped."""
    d = book_dir(slug)
    meta = book_meta(slug)
    weak = ("figure covers", "ruled table detected")
    seen_weak = weak + ("small print at page bottom", "large-print line", "OCR read almost nothing")
    parts = [w for w in why.split("; ") if w.strip()]
    if meta.get("photo_heavy") or seen:
        parts = [w for w in parts if not w.strip().startswith(seen_weak if seen else weak)]
    # the words are on the page, only not bold or a heading: styling, not content
    parts = [w for w in parts if "is not a heading/bold line" not in w]
    if seen:
        # the reviewer compared this page with its image: on a table page the second OCR misses cells on shaded
        # bands (25-72% 'invented' with the content right); in a diagram_labels: skip book the D'd drawing labels
        # are the brief's rule
        if raw is None:
            mdp = d / "md" / f"{fm:04d}.md"
            raw = mdp.read_text(encoding="utf-8") if mdp.exists() else ""
        table = "\n|---" in raw
        skip = meta.get("diagram_labels") == "skip"
        parts = [w for w in parts if not (table and ("% of the OCR words found" in w or "% of the Markdown words" in w))
                 and not (skip and "dropped by D (printed text?)" in w)]
        # a witness word with a near twin on the page is the second OCR's own misread that the reviewer corrected
        # ('bybrida' -> 'hybrida', 'Dablia' -> 'Dahlia')
        page_words = set(re.findall(r"[a-z]{3,}", raw.lower()))
        def corrected(w):
            m = re.match(r"\d+ word\(s\) read by OCR are not on the page: (.+)", w.strip())
            if not m:
                return False
            ws = [x for x in (re.sub(r"[^a-z]", "", t.lower()) for t in m.group(1).split(", ")) if x]
            return bool(ws) and all(any(fuzz.ratio(x, p) >= 80 for p in page_words if abs(len(p) - len(x)) <= 2)
                                    for x in ws)
        parts = [w for w in parts if not corrected(w)]
    return "; ".join(parts)


def check(slug: str, pages: list) -> int:
    """A reviewer's self-check: render the given pages and say, page by page, what is still wrong: lint, commands that
    did not apply, text the OCR read and the page lost, and what the build would reject. -> pages with open points."""
    d, toc, ctx = book_dir(slug), toc_rows(slug), verify_ctx(slug)
    lints = lint(slug, set(pages))
    (d / "md").mkdir(exist_ok=True)
    bad, out, shown = 0, [], {}
    for fm in sorted(pages):
        ann_p = d / "ann" / f"{fm:04d}.txt"
        if not ann_p.exists():
            out.append(f"{fm:04d}:\n  - MISSING: no annotation file ann/{fm:04d}.txt")
            bad += 1
            continue
        raw = render(slug, fm)
        (d / "md" / f"{fm:04d}.md").write_text(raw, encoding="utf-8")
        # a reviewer's own FLAG lines are its report, not a problem to fix; a line code could not read is one
        own = {f.strip() for f in parse_ann(ann_p.read_text(encoding="utf-8"))["flags"]
               if not f.startswith("unparsed annotation line")}
        probs = ["LINT: " + p for p in lints.get(fm, [])]
        flags = [ln[7:].strip() for ln in raw.splitlines() if ln.startswith("@@FLAG")]
        probs += ["FIX: " + f for f in flags if f not in own and f not in lints.get(fm, [])]
        why = open_verify(slug, fm, "; ".join(page_why(slug, fm, ctx, raw)[1]), True, raw)
        probs += ["VERIFY: " + w for w in why.split("; ") if w]
        probs += [f"VERIFY: looks like a duplicate scan of File-Marker {a}"
                  for a, b in ctx["cvd"].get("duplicates", []) if b == fm]
        probs += scan_page(slug, fm, raw, toc)
        bad += bool(probs)
        shown[fm] = probs
        out.append(f"{fm:04d}: OK" if not probs else f"{fm:04d}:\n" + "\n".join(f"  - {p}" for p in probs))
    mark_seen(slug, shown)                      # a reason a reviewer was shown never goes back again
    print(f"check {slug}: {len(pages)} page(s), {bad} with open points")
    print("\n".join(out))
    if bad:
        print(f"Look at each point on the page image. If it is real, fix it in work/{slug}/ann/NNNN.txt "
              f"(work/{slug}/md/NNNN.md shows how the page renders now), then run this command ONCE more. If the page "
              f"is right as it is (a false alarm), change nothing and name it in your reply.")
    return bad


# ---------------------------------------------------------------- after the review
def toc_back(d, m, rep, todo):
    """TOC chain after the review: (1) a top-level heading repeating a TOC title on another page (a recap or
    overview page annotated alone) goes back; (2) a page-less TOC group label ('1. Basics') with no heading of its
    own sends the near-empty pages before its first entry (part openers set as letter art)."""
    rows = []
    for f in sorted((d / "ann").glob("*.txt")):
        txt = f.read_text(encoding="utf-8")
        if "\nTOC\n" in txt:
            rows += [{"level": int(a), "title": t.strip(), "page": pg.strip()} for a, t, pg in
                     re.findall(r"^\|\s*(\d)\s*\|(.+?)\|([^|]*)\|\s*$", txt, re.M)]
    titles = {r["title"] for r in rows}
    tops = {}                                    # fm -> its ## titles (every copy goes back: the linked one may be
    for p in m["pages"]:                         # the recap)
        f = d / "md" / f"{p:04d}.md"
        if f.exists():
            tops[p] = re.findall(r"^#{1,2} (.+?)\s*$", f.read_text(encoding="utf-8"), re.M)
    for w in rep.get("warnings", []):
        mw = re.match(r"Top-level heading not in printed TOC: '(.+)' \(File-Marker (\d+)\)", w)
        if mw and mw.group(1) in titles:
            for p in (p for p in tops if mw.group(1) in tops[p]):
                why = (f"TOC CHAIN: '{mw.group(1)}' is a TOC title and is a ## heading on more than one page. Keep "
                       f"the TOC heading only on the page where that section really starts; on a recap/overview "
                       f"page make it H3 without '= title'")
                if why not in todo.get(p, []):
                    todo.setdefault(p, []).append(why)
    # (index entries as headings, chapter labels, table asterisk notes: page_check.scan_page)
    heads = tops
    for w in rep.get("warnings", []):
        mg = re.match(r"TOC group label '(.+)' linked to its first entry", w)
        if not mg:
            continue
        i = next((k for k, r in enumerate(rows) if r["title"] == mg.group(1)), None)
        nxt = next((r for r in rows[i + 1:] if r["page"]), None) if i is not None else None
        at = nxt and next((p for p in sorted(heads) if any(title_score(h, nxt["title"]) >= 90 for h in heads[p])), None)
        if not at:
            continue
        # from the previous paged row's heading (recap pages repeat titles: not those), else the TOC pages
        before = next((r for r in rows[:i][::-1] if r["page"]), None)
        # any level: the row before 'APPENDIXES' can be a ### section (searching only ## falls back to the TOC
        # pages and sends back far too many pages)
        prev = next((p for p in sorted(heads, reverse=True) if p < at and before
                     and any(title_score(h, before["title"]) >= 90 for h in re.findall(
                         r"^#{1,6} (.+?)(?:\s*\{#[\w-]+\})?\s*$",
                         (d / "md" / f"{p:04d}.md").read_text(encoding="utf-8"), re.M))), None) \
            or max((int(f.stem) for f in (d / "ann").glob("*.txt")
                    if "\nTOC\n" in f.read_text(encoding="utf-8")), default=0)
        def words(p):
            f = d / "md" / f"{p:04d}.md"
            txt = f.read_text(encoding="utf-8") if f.exists() else "@@EMPTY"
            if "@@EMPTY" in txt:                 # an emptied page (E) holds no opener title
                return 99
            return len(" ".join(ln for ln in txt.splitlines() if not ln.startswith("@@")).split())
        cands = [p for p in m["pages"] if prev < p < at and words(p) <= 12][-6:]
        lvl = rows[i]["level"] + 1
        for p in cands:
            todo.setdefault(p, []).append(
                f"TOC CHAIN: the TOC group '{mg.group(1)}' has no heading. If this page is the FIRST page of its "
                f"opener (title, big letters or numeral), write `H{lvl} 0 = {mg.group(1)}` (drop the letter "
                f"fragments with D); on any other page change nothing")


def open_items(slug: str) -> dict:
    """{page: [reason]}: what is still open after the review. Content warnings of the verify step, page checks, lint,
    the reviewers' FLAG lines and build errors; never a reason a reviewer was already shown for that page."""
    d, m, todo = book_dir(slug), manifest(slug), {}
    tri_p = d / "tasks" / "triage.json"
    reviewed = set(json.loads(tri_p.read_text(encoding="utf-8"))["flagged"]) if tri_p.exists() else set()
    if (d / "verify.json").exists():
        for f in json.loads((d / "verify.json").read_text(encoding="utf-8"))["flagged"]:
            why = open_verify(slug, f["fm"], f["why"], f["fm"] in reviewed)
            if why:
                todo.setdefault(f["fm"], []).extend("verify: " + w for w in why.split("; ") if w)
    toc = toc_rows(slug)
    for p in m["pages"]:
        f = d / "md" / f"{p:04d}.md"
        if f.exists():
            todo.setdefault(p, []).extend(scan_page(slug, p, f.read_text(encoding="utf-8"), toc))
    for fm, ps in lint(slug).items():
        todo.setdefault(fm, []).extend("lint: " + p for p in ps)
    seen = load_seen(slug)
    todo = {p: ws for p, ws in ((p, [w for w in ws if bare(w) not in seen.get(p, [])]) for p, ws in todo.items()) if ws}
    for p in m["pages"]:
        f = d / "md" / f"{p:04d}.md"
        for ln in f.read_text(encoding="utf-8").splitlines() if f.exists() else []:
            if ln.startswith("@@FLAG"):
                todo.setdefault(p, []).append("agent: " + ln[6:].strip())
    # build errors: TOC entries with no heading -> the page the TOC points to (via page offset)
    rp, vp = d / "report.json", d / "verify.json"
    if rp.exists() and vp.exists():
        offs = [o for o, n in json.loads(vp.read_text(encoding="utf-8")).get("page_offsets", []) if n >= 3]
        for err in json.loads(rp.read_text(encoding="utf-8"))["errors"]:
            mm = re.match(r"TOC entry not found as heading: '(.+)' \(p (\d+)\)", err)
            if mm and offs:
                fm = int(mm.group(2)) + offs[0]
                for cand in (fm, fm + 1, fm - 1):
                    if cand in m["pages"]:
                        todo.setdefault(cand, []).append(
                            f"BUILD ERROR: TOC entry '{mm.group(1)}' (book page {mm.group(2)}) has no heading; "
                            f"find it on this page (or the next/previous one) and mark it with H at the TOC level")
        # an appendix heading no TOC row links to: its page from the matching warning (e.g. a continuation page
        # that repeats 'APPENDIX' and becomes a second `## Appendix`)
        rep = json.loads(rp.read_text(encoding="utf-8"))
        for err in rep["errors"]:
            ma = re.match(r"Appendix without TOC link: '(.+)'", err)
            for w in rep.get("warnings", []) if ma else []:
                mw = re.match(r"Top-level heading not in printed TOC: '(.+)' \(File-Marker (\d+)\)", w)
                if mw and mw.group(1) == ma.group(1) and int(mw.group(2)) in m["pages"]:
                    todo.setdefault(int(mw.group(2)), []).append(
                        f"BUILD ERROR: heading '{ma.group(1)}' here has no TOC link: if it repeats a title printed "
                        f"on an earlier page (a continuation head), drop it with D; else give it the TOC wording")
        toc_back(d, m, rep, todo)
    return dict(sorted(todo.items()))


# ---------------------------------------------------------------- looking things up
def _json(p, default=None):
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else default


def _cut(s: str, n: int) -> str:
    s = " ".join(str(s).split())
    return s if len(s) <= n else s[:n - 1] + "…"


def show(slug: str, pages: list, draft: bool = False) -> None:
    """One page in full: why it was flagged, the annotation against code's proposal, the rendered text."""
    d = book_dir(slug)
    verdict = (_json(d / "tasks" / "triage.json", {}) or {}).get("verdict", {})
    keep = lambda t: [ln.rstrip() for ln in t.splitlines() if ln.strip() and not ln.startswith("# draft")]  # noqa: E731
    for p in pages:
        v = verdict.get(str(p), {})
        print(f"===== {slug} p{p:04d}: why {v.get('why') or v.get('flag') or '-'}"
              + (f"; weak {v['weak']}" if v.get("weak") else ""))
        a, pr = d / "ann" / f"{p:04d}.txt", d / "ann_auto" / f"{p:04d}.txt"
        al = keep(a.read_text(encoding="utf-8")) if a.exists() else []
        pl = keep(pr.read_text(encoding="utf-8")) if pr.exists() else []
        if al:
            print("--- ann" + (" (lines marked + are not in code's proposal)" if pl else "") + ":")
            print("\n".join(("+ " if pl and ln not in pl else "  ") + _cut(ln, 170) for ln in al[:60]))
            gone = [ln for ln in pl if ln not in al]
            if gone:
                print("--- proposal lines the reviewer removed:\n" + "\n".join("- " + _cut(ln, 170) for ln in gone[:25]))
        elif pl:
            print("--- proposal (no annotation yet):\n" + "\n".join("  " + _cut(ln, 170) for ln in pl[:60]))
        m = d / "md" / f"{p:04d}.md"
        if m.exists():
            ml = m.read_text(encoding="utf-8").splitlines()
            print(f"--- md ({len(ml)} lines):\n" + "\n".join(_cut(ln, 170) for ln in ml[:45] if ln.strip()))
        if draft and (d / "draft" / f"{p:04d}.txt").exists():
            dl = (d / "draft" / f"{p:04d}.txt").read_text(encoding="utf-8").splitlines()
            print("--- draft:\n" + "\n".join(_cut(ln, 150) for ln in dl[:90] if ln.strip()))


def find(slugs: list, text: str, limit: int = 6) -> None:
    """Where a text sits: the output file (line, File-Marker) and the rendered pages."""
    key = lambda s: re.sub(r"\s+", " ", s).lower()  # noqa: E731
    want = key(text)
    for s in slugs:
        d, hits = book_dir(s), []
        if not (d / "manifest.json").exists():
            continue
        o = out_md(s)
        if o.exists():
            fm = "-"
            for i, ln in enumerate(o.read_text(encoding="utf-8").splitlines(), 1):
                m = re.search(r"File-Marker \{?(\d+)\}?", ln)
                if m:
                    fm = m.group(1)
                k = key(ln)
                if want in k:
                    at = k.index(want)
                    hits.append(f"  output line {i} (after File-Marker {fm}): {_cut(ln[max(0, at - 60):at + len(text) + 80], 170)}")
        pages = [int(f.stem) for f in sorted((d / "md").glob("*.md")) if want in key(f.read_text(encoding="utf-8"))] \
            if (d / "md").exists() else []
        if hits or pages:
            print(f"{s}: {len(hits)} output line(s); md pages {pages[:20]}")
            print("\n".join(hits[:limit]))
