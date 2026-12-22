"""The workspace: where books, settings and results live.

A workspace is any folder with a `leafproof.toml` (written by `leafproof init`):

    leafproof.toml        settings (every one of them optional)
    work/<book>/          everything the pipeline knows about one book, page by page
    output/               the finished files: <title>.md, <title>.txt, <title>.json, Report.md

It is found from the current folder upwards, or named by the LEAFPROOF_HOME environment variable.
"""
import json
import os
import re
import shutil
import tomllib
from functools import lru_cache
from pathlib import Path

CONFIG_NAME = "leafproof.toml"

DEFAULT_CONFIG = """\
# leafproof settings. Every line is optional; the values shown are the defaults.

[tools]
# tesseract = "C:/Program Files/Tesseract-OCR/tesseract.exe"   # only if it is not on PATH

[reader]
# image = "leafproof-reader:0.1"      # built by `leafproof setup`
# layout_batch = 4                    # pages per layout call
# stall_seconds = 240                 # a reader without a new page for this long is restarted

[prep]
# workers = 8                         # parallel Tesseract processes
"""


class WorkspaceError(SystemExit):
    """A problem the user can fix; printed without a traceback."""


@lru_cache(maxsize=1)
def root() -> Path:
    """The workspace folder."""
    home = os.environ.get("LEAFPROOF_HOME")
    if home:
        return Path(home).expanduser().resolve()
    here = Path.cwd().resolve()
    for d in (here, *here.parents):
        if (d / CONFIG_NAME).exists():
            return d
    raise WorkspaceError(f"no {CONFIG_NAME} here or in a parent folder: run `leafproof init` in the folder "
                         f"that should hold your books")


@lru_cache(maxsize=1)
def config() -> dict:
    p = root() / CONFIG_NAME
    if not p.exists():
        return {}
    try:
        return tomllib.loads(p.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as e:
        raise WorkspaceError(f"{p}: {e}") from None


def setting(section: str, key: str, default):
    return config().get(section, {}).get(key, default)


def tesseract_exe() -> str:
    """Tesseract from leafproof.toml, PATH, or its usual Windows folder."""
    found = setting("tools", "tesseract", None) or shutil.which("tesseract")
    if not found:
        usual = Path(os.environ.get("PROGRAMFILES", "C:/Program Files")) / "Tesseract-OCR" / "tesseract.exe"
        found = str(usual) if usual.exists() else None
    if not found:
        raise WorkspaceError("Tesseract not found: install it (see `leafproof doctor`) or set [tools] tesseract "
                             f"in {CONFIG_NAME}")
    return found


# ---------------------------------------------------------------- books
def book_dir(slug: str) -> Path:
    return root() / "work" / slug


def out_dir() -> Path:
    return root() / "output"


def out_md(slug: str) -> Path:
    """The finished Markdown file of a book (named like its PDF)."""
    return out_dir() / f"{Path(manifest(slug)['pdf']).stem}.md"


def books() -> list:
    d = root() / "work"
    return sorted(p.parent.name for p in d.glob("*/source.json")) if d.exists() else []


def resolve(names: list) -> list:
    """Book names from the command line; none (or "all") = every book in the workspace."""
    known = books()
    if not names or names == ["all"]:
        if not known:
            raise WorkspaceError("no books yet: add one with `leafproof add <file.pdf>`")
        return known
    for n in names:
        if n not in known:
            raise WorkspaceError(f"unknown book '{n}' (known: {', '.join(known) or 'none'})")
    return list(dict.fromkeys(names))


def slugify(text: str) -> str:
    """'The Elements of Style (1920).pdf' -> 'the-elements-of-style-1920', at most 40 characters."""
    words = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return words[:40].rstrip("-") or "book"


def source_pdf(slug: str) -> Path:
    p = Path(json.loads((book_dir(slug) / "source.json").read_text(encoding="utf-8"))["pdf"])
    if not p.exists():
        raise WorkspaceError(f"{slug}: the PDF is gone: {p}")
    return p


def manifest(slug: str) -> dict:
    p = book_dir(slug) / "manifest.json"
    if not p.exists():
        raise WorkspaceError(f"{slug}: not prepared yet, run `leafproof prep {slug}`")
    return json.loads(p.read_text(encoding="utf-8"))


def book_meta(slug: str) -> dict:
    """meta.yaml of a book ({} when it is not written yet)."""
    import yaml
    p = book_dir(slug) / "meta.yaml"
    return (yaml.safe_load(p.read_text(encoding="utf-8")) or {}) if p.exists() else {}


def witness_text(slug: str, fm: int) -> str:
    """The OCR text of a page that its Markdown is checked against."""
    p = book_dir(slug) / "ocr" / f"{fm:04d}.txt"
    return p.read_text(encoding="utf-8") if p.exists() else ""


@lru_cache(maxsize=8)
def _image_facts(path: Path, changed: int) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))["pages"]


def page_height(slug: str, fm: int) -> int:
    """Height of the page image in pixels, from cv.json: a book can be built after `leafproof clean`."""
    p = book_dir(slug) / "cv.json"
    return _image_facts(p, p.stat().st_mtime_ns)[str(fm)]["height"]
