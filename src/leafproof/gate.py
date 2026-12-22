"""Build a book and decide whether it is good enough: `leafproof build` ends in PASS or in a list of what to fix."""
import json
import re
from pathlib import Path

from .annotations import parse_ann, render
from .assemble import assemble
from .audit import audit
from .draft import ocr_lines
from .scan import REVIEW_ONLY, scan
from .verify import verify
from .workspace import book_dir, book_meta, manifest, out_dir, out_md


def newest_input(slug: str) -> float:
    d = book_dir(slug)
    files = [*d.glob("ann/*.txt"), d / "meta.yaml"]
    return max((f.stat().st_mtime for f in files if f.exists()), default=0)


def gate_state(slug: str) -> str:
    """PASS | FAIL | stale (an annotation changed after the last build) | - (not built)."""
    p = book_dir(slug) / "gate.json"
    if not p.exists():
        return "-"
    gate = json.loads(p.read_text(encoding="utf-8"))
    return "stale" if newest_input(slug) > gate["inputs_mtime"] else gate["status"]


def unreviewed(slug: str) -> tuple:
    """(pages without any annotation, those of them with a proposal by code)."""
    d = book_dir(slug)
    open_pages = [p for p in manifest(slug)["pages"] if not (d / "ann" / f"{p:04d}.txt").exists()]
    return open_pages, [p for p in open_pages if (d / "ann_auto" / f"{p:04d}.txt").exists()]


def printed_twice(slug: str, md: Path, block: str) -> bool:
    """A repeated block is the book's own when the drafts hold it as often as the output (two forms that share a
    clause). A block the pipeline doubled has more copies in the output than in the drafts."""
    def key(s):
        return re.sub(r"[^a-z0-9]", "", s.lower())
    k = key(block)[:40]
    if len(k) < 30:
        return False
    drafts = "".join(key(re.sub(r"(?m)^L\d+:\s?|^#.*$", "", f.read_text(encoding="utf-8")))
                     for f in sorted((book_dir(slug) / "draft").glob("*.txt")))
    return drafts.count(k) >= key(md.read_text(encoding="utf-8")).count(k)


def letters(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", s.lower())


def reviewed_breaks(slug: str) -> set:
    """The first letters of every line a reviewer started a paragraph with (P). Such a break is printed, also in the
    middle of a sentence: "... are commonly replaced by" / "the heel of Achilles" (a set-off example)."""
    out = set()
    for f in (book_dir(slug) / "ann").glob("*.txt"):
        text = f.read_text(encoding="utf-8")
        if "# auto:" not in text:
            chosen = parse_ann(text)["newpar"]
            out |= {letters(ln["text"])[:12] for ln in ocr_lines(slug, int(f.stem)) if ln["n"] in chosen}
    return out


def qa_gate(slug: str) -> tuple:
    """(PASS | FAIL, {issue: count}, {issue: examples}) of a built book."""
    md = out_md(slug)
    report = json.loads((book_dir(slug) / "report.json").read_text(encoding="utf-8"))
    res = audit(md)
    issues, examples = dict(res["issues"]), {k: [v] for k, v in res["examples"].items()}
    found = scan(md)
    if found.get("dup_block"):
        found["dup_block"] = [b for b in found["dup_block"] if not printed_twice(slug, md, b)]
    if found.get("mid_split"):
        breaks = reviewed_breaks(slug)
        found["mid_split"] = [s for s in found["mid_split"] if letters(s.split(" // ")[1])[:12] not in breaks]
    for k, v in found.items():
        if v and k not in REVIEW_ONLY:
            issues[k], examples[k] = len(v), v[:3]
    if not report.get("toc_entries"):
        issues.pop("no_toc_links", None)                  # the book prints no contents page: nothing to link
    if report["errors"]:
        issues["assembly_errors"], examples["assembly_errors"] = len(report["errors"]), report["errors"][:5]
    issues = {k: v for k, v in issues.items() if v}
    return ("FAIL" if issues else "PASS"), issues, examples


def build(slug: str, use_proposals: bool = False) -> bool:
    """Render every page, check it against the OCR, assemble the book, run the gate."""
    d = book_dir(slug)
    if not (d / "meta.yaml").exists():
        raise SystemExit(f"{slug}: no meta.yaml yet, run `leafproof describe {slug}`")
    open_pages, proposed = unreviewed(slug)
    if len(open_pages) > len(proposed):
        raise SystemExit(f"{slug}: {len(open_pages) - len(proposed)} pages have no annotation yet, run "
                         f"`leafproof triage {slug}`")
    if open_pages and not use_proposals:
        raise SystemExit(f"{slug}: {len(open_pages)} flagged pages wait for their review (`leafproof tasks {slug}`). "
                         f"To build without a review: `leafproof build {slug} --use-proposals`")
    (d / "md").mkdir(exist_ok=True)
    for fm in manifest(slug)["pages"]:
        src = "ann_auto" if fm in proposed else "ann"
        (d / "md" / f"{fm:04d}.md").write_text(render(slug, fm, src), encoding="utf-8")
    flagged = verify(slug)
    report = assemble(slug)
    report["unreviewed"] = open_pages
    (d / "report.json").write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    status, issues, examples = qa_gate(slug)
    (d / "gate.json").write_text(json.dumps({"status": status, "issues": issues, "inputs_mtime": newest_input(slug)},
                                            indent=1), encoding="utf-8")
    toc = f"{report['toc_linked']}/{report['toc_entries']} contents entries linked" if report["toc_entries"] \
        else "no printed contents page"
    print(f"{slug}: {status}  {report['total_pages']} pages, {report['headings']} headings, {toc}, "
          f"{len(flagged)} pages with a warning" + (f", {len(open_pages)} not reviewed" if open_pages else ""))
    for k, n in issues.items():
        print(f"    {k}: {n}   e.g. {str(examples.get(k, [''])[0])[:130]}")
    print(f"    {out_md(slug)}")
    return status == "PASS"


def write_report(slugs: list) -> Path:
    """output/Report.md: per book what was built, and everything that is not perfect."""
    lines = ["# Conversion report", ""]
    for s in slugs:
        if not (book_dir(s) / "report.json").exists():
            continue
        r = json.loads((book_dir(s) / "report.json").read_text(encoding="utf-8"))
        stem = Path(r["book"]).stem
        status, issues, _ = qa_gate(s)

        def pages(ps):
            return ", ".join(map(str, ps)) or "none"
        lines += [f"## {book_meta(s).get('Title', stem)}", "",
                  f"- Files: `{stem}.md`, `{stem}.txt` (identical), `{stem}.json`",
                  f"- Final check: {status}" + (f" {issues}" if issues else ""),
                  f"- Total_Pages (last File-Marker): {r['total_pages']}",
                  f"- Contents entries linked: {r['toc_linked']} of {r['toc_entries']}" if r["toc_entries"]
                  else "- No table of contents printed in the book",
                  f"- Headings with an id: {r['headings']}",
                  f"- Blank PDF pages (no marker): {pages(r['blank_pages'])}",
                  f"- Pages without text (no marker): {pages(r['empty_pages'])}",
                  f"- Flagged pages that were not reviewed: {pages(r.get('unreviewed', []))}",
                  f"- Footnote markers removed (the book prints no note for them): {len(r['removed_footnotes'])}"]
        lines += [f"  - Book Page {x['book_page']} / File-Marker {x['file_marker']}: marker {x['marker']}"
                  for x in r["removed_footnotes"]]
        if r["unreferenced_notes"]:
            lines.append(f"- Notes kept as plain text (no marker in the body): {len(r['unreferenced_notes'])}")
            lines += [f"  - File-Marker {x['file_marker']}: note {x['note']}" for x in r["unreferenced_notes"]]
        look = [w for w in r["warnings"] if re.search(r"printed page|page number|neighbours", w)]
        checked = book_dir(s) / "verify.json"
        if checked.exists():
            look += [f"File-Marker {x['fm']}: {x['why']}" for x in json.loads(checked.read_text(encoding="utf-8"))["flagged"]]
        if look:
            lines += [f"- Worth a look (the checks had a doubt; the page can be right): {len(look)}", *[f"  - {x}" for x in look]]
        lines += [f"- Note: {x}" for x in book_meta(s).get("notes", [])]
        lines.append("")
    out = out_dir() / "Report.md"
    out.parent.mkdir(exist_ok=True)
    out.write_text("\n".join(lines), encoding="utf-8", newline="\n")
    return out
