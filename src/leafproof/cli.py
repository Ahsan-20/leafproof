"""leafproof: PDF to Markdown for scanned books, with page numbers you can cite.

Typical run:
    leafproof init                 create a library folder
    leafproof setup                install the OCR models (once)
    leafproof add book.pdf         add a book
    leafproof prep                 read every page
    leafproof describe             find the title, author and contents
    leafproof triage               finish the plain pages, flag the rest for review
    leafproof build                build the book, check it and write output/
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

from . import __version__


def parse_pages(spec: str) -> list:
    from .annotations import parse_nums
    try:
        return parse_nums(spec)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a page list: '{spec}' (example: 12,40-45)") from None


# ---------------------------------------------------------------- set up
def cmd_init(a):
    from .workspace import CONFIG_NAME, DEFAULT_CONFIG
    d = Path(a.folder).resolve()
    d.mkdir(parents=True, exist_ok=True)
    if (d / CONFIG_NAME).exists():
        print(f"{d} is a workspace already")
        return
    (d / CONFIG_NAME).write_text(DEFAULT_CONFIG, encoding="utf-8")
    for sub in ("work", "output"):
        (d / sub).mkdir(exist_ok=True)
    print(f"workspace ready: {d}")


def cmd_doctor(a):
    from . import runtime
    from .workspace import WorkspaceError, root, tesseract_exe
    ok = True

    def line(good, what, detail, required=True):
        nonlocal ok
        ok = ok and (good or not required)
        print(f"  {'ok  ' if good else 'MISSING' if required else 'note'}  {what}: {detail}")

    line(sys.version_info >= (3, 11), "Python", sys.version.split()[0])
    try:
        line(True, "workspace", root())
    except WorkspaceError as e:
        line(False, "workspace", e)
    try:
        exe = tesseract_exe()
        v = subprocess.run([exe, "--version"], capture_output=True, text=True, errors="replace")
        line(v.returncode == 0, "Tesseract", (v.stdout + v.stderr).splitlines()[0])
        langs = subprocess.run([exe, "--list-langs"], capture_output=True, text=True, errors="replace")
        line({"eng", "osd"} <= set((langs.stdout + langs.stderr).split()), "Tesseract data", "eng and osd")
    except (WorkspaceError, OSError, IndexError) as e:
        line(False, "Tesseract", f"{e} (https://tesseract-ocr.github.io/tessdoc/Installation.html)")
    gpus = runtime.gpu_info()
    line(any(mem >= 7500 for _, mem in gpus), "NVIDIA GPU with 8 GB",
         ", ".join(f"{n} ({mem / 1024:.0f} GB)" for n, mem in gpus) or "none found by nvidia-smi")
    try:
        up = runtime.docker("info").returncode == 0
        line(up, "Docker", "running" if up else "not running")
        if up:
            for image in (runtime.reader_image(), runtime.SERVER_IMAGE):
                have = runtime.docker("image", "inspect", image).returncode == 0
                line(have, "image", image.split("/")[-1][:60] + ("" if have else " (run `leafproof setup`)"))
    except WorkspaceError as e:
        line(False, "Docker", e)
    others = runtime.other_gpu_programs()
    if others:
        line(False, "GPU", f"also used by {', '.join(others)}", required=False)
    print("everything is in place" if ok else "fix the lines marked MISSING, then run doctor again")
    return 0 if ok else 1


def cmd_setup(a):
    from . import runtime
    runtime.setup()


def cmd_add(a):
    from .workspace import WorkspaceError, book_dir, root, slugify
    root()
    if a.name and len(a.pdf) > 1:
        raise WorkspaceError("--name works with one PDF at a time")
    for f in a.pdf:
        pdf = Path(f).resolve()
        if not pdf.is_file() or pdf.suffix.lower() != ".pdf":
            raise WorkspaceError(f"not a PDF: {f}")
        slug = slugify(a.name or pdf.stem)
        src = book_dir(slug) / "source.json"
        if src.exists() and json.loads(src.read_text(encoding="utf-8"))["pdf"] != pdf.as_posix():
            raise WorkspaceError(f"there is another book called '{slug}': choose a name with --name")
        src.parent.mkdir(parents=True, exist_ok=True)
        src.write_text(json.dumps({"pdf": pdf.as_posix()}, indent=1), encoding="utf-8")
        print(f"{slug}: {pdf.name}")


# ---------------------------------------------------------------- the pipeline
def cmd_prep(a):
    from .prep import prep
    from .workspace import resolve
    prep(resolve(a.book), a.force)


def cmd_describe(a):
    from .describe import describe
    from .workspace import resolve
    for s in resolve(a.book):
        print(f"{s}:")
        describe(s)


def cmd_triage(a):
    from .triage import triage
    from .workspace import book_dir, resolve
    for s in resolve(a.book):
        if not (book_dir(s) / "meta.yaml").exists():
            raise SystemExit(f"{s}: describe the book first (`leafproof describe {s}`): triage needs its contents pages")
        r = triage(s)
        n, f = r["pages"], len(r["flagged"])
        print(f"{s}: {n} pages, {f} flagged for review ({100 * f / max(1, n):.0f}%), {len(r['auto'])} annotated by code")
        for why, k in list(r["reasons"].items())[:8]:
            print(f"    {k:4} {why}")


def cmd_build(a):
    from .gate import build, write_report
    from .workspace import books, resolve
    ok = all([build(s, a.use_proposals) for s in resolve(a.book)])
    print(f"report: {write_report(books())}")
    return 0 if ok else 1


# ---------------------------------------------------------------- the review
def cmd_tasks(a):
    from .page_check import mark_seen
    from .review import open_items, open_tasks, review_plan
    from .workspace import WorkspaceError, manifest, resolve
    out, slugs = [], resolve(a.book)
    if a.add:
        if len(slugs) != 1:
            raise WorkspaceError("--add works with one book at a time")
        unknown = set(a.add) - set(manifest(slugs[0])["pages"])
        if unknown:
            raise WorkspaceError(f"{slugs[0]} has no text on these pages: {', '.join(map(str, sorted(unknown)))}")
        out, slugs = review_plan(slugs[0], {p: [f"requested: {a.why}"] for p in a.add}, recheck=True), []
    for s in slugs:
        if a.recheck:
            items = open_items(s)
            plan = review_plan(s, items, recheck=True) if items else []
            mark_seen(s, items)                               # sent once: a settled reason never comes back
            out += plan
        else:
            out += open_tasks(s)
    if a.json:
        print(json.dumps(out))
        return
    print(f"{len(out)} open task(s), {sum(len(e['pages'].split(',')) for e in out)} pages")
    for e in out:
        print(f"  work/{e['book']}/tasks/{e['name'].split('/')[1]}.txt   pages {e['pages']}")


def cmd_check(a):
    from .review import check
    from .workspace import resolve
    return 1 if check(resolve([a.book])[0], a.pages) else 0


def cmd_show(a):
    from .review import show
    from .workspace import resolve
    show(resolve([a.book])[0], a.pages, a.draft)


def cmd_find(a):
    from .review import find
    from .workspace import resolve
    find(resolve(a.book), a.text)


def cmd_stats(a):
    from .review import review_log
    from .stats import report
    from .workspace import book_dir, resolve
    books = [s for s in resolve(a.book) if (book_dir(s) / "tasks" / "triage.json").exists()]
    for s in books:
        review_log(s)
    report(books)


# ---------------------------------------------------------------- housekeeping
def cmd_status(a):
    from .gate import gate_state, unreviewed
    from .workspace import book_dir, manifest, resolve
    books = resolve(a.book)
    print(f"{'book':42}{'pages':>6}  {'step':34}result")
    for s in books:
        d = book_dir(s)
        if not (d / "manifest.json").exists():
            print(f"{s:42}{'-':>6}  {'added: run prep':34}-")
            continue
        m = manifest(s)
        todo, _ = unreviewed(s)
        step = "prep not finished: run prep again" if m.get("prep_incomplete") else \
            "prepared: run describe" if not (d / "meta.yaml").exists() else \
            "described: run triage" if not (d / "tasks" / "triage.json").exists() else \
            f"{len(todo)} pages wait for review" if todo else "all pages annotated"
        print(f"{s:42}{len(m['pages']):>6}  {step:34}{gate_state(s)}")


def cmd_clean(a):
    """Page images are most of a book's disk use and can be made again; text, annotations and output stay."""
    from .gate import gate_state
    from .workspace import book_dir, resolve
    total = 0
    for s in resolve(a.book):
        dirs = [book_dir(s) / sub for sub in ("pages", "view", "view_s")]
        size = sum(f.stat().st_size for d in dirs if d.exists() for f in d.iterdir())
        if not size:
            continue
        if gate_state(s) != "PASS":
            print(f"{s}: kept (its build has not passed)")
            continue
        total += size
        print(f"{s}: {'deleted' if a.yes else 'would delete'} {size / 1e6:.0f} MB of page images")
        for d in dirs if a.yes else []:
            shutil.rmtree(d, ignore_errors=True)
    if not a.yes:
        print(f"{total / 1e6:.0f} MB; nothing deleted yet, add --yes to delete")


# ---------------------------------------------------------------- parser
def parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="leafproof", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--version", action="version", version=f"leafproof {__version__}")
    sub = ap.add_subparsers(dest="command", metavar="command", required=True)

    def add(name, func, text, books=True):
        p = sub.add_parser(name, help=text, description=text)
        p.set_defaults(func=func)
        if books:
            p.add_argument("book", nargs="*", help="book names (default: every book in the workspace)")
        return p

    add("init", cmd_init, "create a library folder", False).add_argument("folder", nargs="?", default=".")
    add("doctor", cmd_doctor, "check that everything is installed", False)
    add("setup", cmd_setup, "install the OCR models (once)", False)
    p = add("add", cmd_add, "add books (PDF files)", False)
    p.add_argument("pdf", nargs="+")
    p.add_argument("--name", help="short name of the book (default: from the file name)")
    add("prep", cmd_prep, "read every page").add_argument(
        "--force", action="store_true", help="start again from the PDF")
    add("describe", cmd_describe, "find the title, author and contents")
    add("triage", cmd_triage, "finish the plain pages, flag the rest for review")
    p = add("tasks", cmd_tasks, "list the pages to review")
    p.add_argument("--recheck", action="store_true", help="after a build: tasks for what is still open")
    p.add_argument("--add", type=parse_pages, metavar="PAGES", help="a task for these File-Markers of one book, e.g. 12,40-45")
    p.add_argument("--why", default="compare the whole page with its image", help="with --add: what looks wrong")
    p.add_argument("--json", action="store_true", help="as JSON, for the review workflow")
    p = add("check", cmd_check, "check your fixes on these pages", False)
    p.add_argument("book")
    p.add_argument("--pages", type=parse_pages, required=True, help="File-Markers, e.g. 12,40-45")
    add("build", cmd_build, "build the book, check it and write output/").add_argument(
        "--use-proposals", action="store_true", help="build without a review: flagged pages use code's own proposal")
    add("status", cmd_status, "show how far each book is")
    p = add("show", cmd_show, "show everything about one page", False)
    p.add_argument("book")
    p.add_argument("pages", type=parse_pages)
    p.add_argument("--draft", action="store_true", help="also print the numbered draft")
    p = add("find", cmd_find, "search the text", False)
    p.add_argument("text")
    p.add_argument("book", nargs="*")
    add("stats", cmd_stats, "show what the reviews changed")
    add("clean", cmd_clean, "delete the page images of finished books").add_argument(
        "--yes", action="store_true", help="really delete (default: only say what would go)")
    return ap


def main(argv=None) -> int:
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    os.environ.setdefault("PYTHONUTF8", "1")
    a = parser().parse_args(argv)
    try:
        return a.func(a) or 0
    except KeyboardInterrupt:
        print("\nstopped; run the same command again to resume", file=sys.stderr)
        return 130


if __name__ == "__main__":
    sys.exit(main())
