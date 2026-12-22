"""Numbered page drafts."""
import hashlib
import json
from pathlib import Path

from .imaging import parse_tsv
from .workspace import book_dir, manifest


def ocr_lines(slug: str, fm: int) -> list:
    tsv = (book_dir(slug) / "ocr" / f"{fm:04d}.tsv").read_text(encoding="utf-8")
    _, lines = parse_tsv(tsv)
    for i, l in enumerate(lines, 1):
        l["n"] = i
    return lines


def region_labels(slug: str, fm: int) -> dict:
    """Block number -> layout label (text, paragraph_title, figure_title, figure_text, recovered...)."""
    p = book_dir(slug) / "regions" / f"{fm:04d}.json"
    if not p.exists():
        return {}
    labels = {r["block"]: r["label"] for r in json.loads(p.read_text(encoding="utf-8"))}
    return {} if "whole_page_fallback" in labels.values() else labels   # whole-page OCR: no layout regions


def draft_hash(lines: list) -> str:
    """Fingerprint of the numbered OCR lines an annotation refers to (stale-annotation check)."""
    return hashlib.sha1("\n".join(f"{l['n']}:{l['text']}" for l in lines).encode("utf-8")).hexdigest()[:8]


def write_draft(slug: str, fm: int) -> Path:
    lines = ocr_lines(slug, fm)
    from .vl_draft import check_record, draft_source
    rec = check_record(slug, fm)
    source = draft_source(rec) if rec else "tesseract"     # a flagged page can still have the VL reader's draft
    src = {"vl": "PaddleOCR-VL", "witness": "PP-OCRv6"}.get(source, "Tesseract OCR")
    out = [f"# {src} draft of page {fm:04d}. Lines are numbered; a blank line between groups = new OCR paragraph.",
           f"# draft:{draft_hash(lines)}"]
    labels = region_labels(slug, fm)                     # what the layout model saw (caption, title...)
    if source == "vl":
        hs = rec["hints"]
        out += hs[:40] + ([f"# check page: {len(hs) - 40} more VL/OCR disagreements not listed"] if len(hs) > 40 else [])
    else:                                                # second-OCR disagreements + likely fractions
        from .witness import hints
        out += (rec["hints"] if rec else []) + hints(slug, fm, lines)
    prev = None
    for l in lines:
        key = (l["block"], l["par"])
        if prev is not None and key != prev:
            out.append("")
        if labels and (prev is None or l["block"] != prev[0]):
            out.append(f"# region {l['block']}: {labels.get(l['block'], 'text')}")
        out.append(f"L{l['n']:03d}: {l['text']}")
        prev = key
    p = book_dir(slug) / "draft" / f"{fm:04d}.txt"
    p.parent.mkdir(exist_ok=True)
    p.write_text("\n".join(out) + "\n", encoding="utf-8")
    return p


def write_drafts(slug: str) -> int:
    pages = manifest(slug)["pages"]
    for fm in pages:
        write_draft(slug, fm)
    return len(pages)
