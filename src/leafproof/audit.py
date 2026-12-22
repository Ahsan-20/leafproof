"""Audit finished .md books against the main output rules.

A quick audit, not the full QA gate of the build.

Checks per file:
  yaml        all 6 fields present; Total_Pages == last File-Marker
  markers     File-Markers strictly increasing, no duplicates
  toc         every (#id) link resolves to a heading {#id}
  anchors     every heading has {#id}; no duplicate ids; ids are short
  headings    no "#Word" headings (missing space)
  footnotes   every [^id] has exactly one definition, every definition is used,
              every definition starts with a [Source: ...] marker
  tables      a marker sits directly above every table (blank lines allowed)
  charts      a marker sits directly above every "> **Chart" block
  clean       no HTML tags, image paths, or AI chatter
  txt         sibling .txt (if present) is byte-identical
"""
import re
from collections import Counter
from pathlib import Path

import yaml

YAML_FIELDS = ["Title", "Author", "Edition", "Total_Pages", "Primary_Topics", "tags"]
MARKER_RE = re.compile(r"\[Source: Book Page ([^/\]]+?) / File-Marker \{(\d+)\}\]")
HEADING_RE = re.compile(r"^(#{1,6})\s+(.*?)\s*$")
ANCHOR_RE = re.compile(r"\{#([A-Za-z0-9_.:-]+)\}\s*$")
LINK_RE = re.compile(r"\]\(#([^)\s]+)\)")
FN_REF_RE = re.compile(r"\[\^([^\]\s]+)\](?!:)")
FN_DEF_RE = re.compile(r"^\[\^([^\]\s]+)\]:\s*(.*)$")
HTML_RE = re.compile(r"</?(?:div|span|p|br|img|table|tr|td|th|sup|sub|a|b|i|u|font|center)\b[^>]*>", re.I)
# image paths left by converters: markdown images, paths with a slash, hash-like names ('2dfa6ac...img.jpg').
# A file name in the book's own prose is text ('named something like IMG3478.jpg')
IMG_PATH_RE = re.compile(r"!\[[^\]]*\]\([^)]*\)|[\w.-]*[/\\][\w.-]+\.(?:jpe?g|png|gif|tiff?)\b"
                         r"|\b[0-9a-f]{8,}[\w-]*\.(?:jpe?g|png|gif|tiff?)\b", re.I)
# Assistant phrases only: books print "I cannot stress this enough" or "let me know if...".
CHATTER_RE = re.compile(r"here is the (?:converted|markdown)|as an ai\b|i (?:cannot|can't|am unable to|'m unable to) "
                        r"(?:transcribe|reproduce|provide the (?:full|complete)|assist with)|"
                        r"let me know if you(?:'d| would)? (?:like|want) me to", re.I)
BAD_HEADING_RE = re.compile(r"^#{1,6}[^\s#]")
SHORT_ID_MAX = 24


def split_yaml(text: str):
    if not text.startswith("---"):
        return None, text
    end = text.find("\n---", 3)
    if end == -1:
        return None, text
    try:
        data = yaml.safe_load(text[3:end]) or {}
    except yaml.YAMLError:
        data = {"__error__": True}
    return data, text[end + 4:]


def prev_nonblank(lines, i):
    j = i - 1
    while j >= 0 and not lines[j].strip():
        j -= 1
    return lines[j] if j >= 0 else ""


def audit(md_path: Path) -> dict:
    text = md_path.read_text(encoding="utf-8", errors="replace")
    meta, body = split_yaml(text)
    lines = body.splitlines()
    issues = Counter()
    examples = {}

    def flag(kind, example=None, n=1):
        issues[kind] += n
        if example is not None and kind not in examples:
            examples[kind] = str(example)[:120]

    # YAML
    markers = [(m.group(1).strip(), int(m.group(2))) for m in MARKER_RE.finditer(body)]
    if meta is None:
        flag("yaml_missing")
    else:
        for f in YAML_FIELDS:
            if f not in meta:
                flag("yaml_field_missing", f)
        if markers and "Total_Pages" in meta:
            last = max(fm for _, fm in markers)
            if str(meta["Total_Pages"]) != str(last):
                flag("total_pages_mismatch", f"{meta['Total_Pages']} vs last marker {last}")

    # Markers: page-start markers are those on their own line; markers repeated above
    # tables/charts/notes are allowed to repeat the same number.
    seq = []
    for ln in lines:
        m = MARKER_RE.fullmatch(ln.strip())
        if m:
            seq.append(int(m.group(2)))
    for a, b in zip(seq, seq[1:]):
        if b < a:
            flag("marker_decreasing", f"{a} -> {b}")
    if not markers:
        flag("no_markers")

    # Headings and anchors
    ids = []
    in_code = False
    for i, ln in enumerate(lines):
        if ln.startswith("```"):
            in_code = not in_code
        if in_code:
            continue
        if BAD_HEADING_RE.match(ln) and not ln.startswith("#" * 7):
            flag("heading_no_space", ln)
        h = HEADING_RE.match(ln)
        if not h:
            continue
        a = ANCHOR_RE.search(h.group(2))
        if not a:
            flag("heading_no_anchor", ln)
            continue
        ids.append(a.group(1))
        if len(a.group(1)) > SHORT_ID_MAX:
            flag("anchor_not_short", a.group(1))
    id_set = set(ids)
    for k, v in Counter(ids).items():
        if v > 1:
            flag("anchor_duplicate", k, v - 1)

    # TOC / internal links
    links = LINK_RE.findall(body)
    if not links:
        flag("no_toc_links")
    for target in links:
        if target not in id_set:
            flag("dead_link", target)

    # Footnotes
    defs = Counter()
    for ln in lines:
        d = FN_DEF_RE.match(ln)
        if d:
            defs[d.group(1)] += 1
            if not MARKER_RE.match(d.group(2).strip()):
                flag("fn_def_no_marker", d.group(1))
    refs = Counter(FN_REF_RE.findall(body))
    for r in refs:
        if r not in defs:
            flag("fn_dead_ref", r)
    for d, n in defs.items():
        if n > 1:
            flag("fn_duplicate_def", d, n - 1)
        if d not in refs:
            flag("fn_unused_def", d)

    # Tables and charts need a marker directly above
    in_table = False
    for i, ln in enumerate(lines):
        is_row = ln.lstrip().startswith("|")
        if is_row and not in_table:
            if not MARKER_RE.fullmatch(prev_nonblank(lines, i).strip()):
                flag("table_no_marker", ln)
        in_table = is_row
        if ln.startswith("> **Chart") and not MARKER_RE.fullmatch(prev_nonblank(lines, i).strip()):
            flag("chart_no_marker", ln)

    # Cleanliness
    for ln in lines:
        if HTML_RE.search(ln):
            flag("html_tag", ln)
        if IMG_PATH_RE.search(ln):
            flag("image_path", ln)
        if CHATTER_RE.search(ln):
            flag("ai_chatter", ln)

    # .txt twin
    txt = md_path.with_suffix(".txt")
    if txt.exists() and txt.read_bytes() != md_path.read_bytes():
        flag("txt_differs")

    return {"file": md_path.name, "markers": len(markers), "headings": len(ids),
            "links": len(links), "footnotes": sum(defs.values()),
            "issues": issues, "examples": examples}
