import json

import pytest

from leafproof import vocabulary, workspace


@pytest.fixture
def ws(tmp_path, monkeypatch):
    """An empty workspace; every cached lookup starts fresh."""
    monkeypatch.setenv("LEAFPROOF_HOME", str(tmp_path))
    for f in (workspace.root, workspace.config, vocabulary.book_words):
        f.cache_clear()
    yield tmp_path
    for f in (workspace.root, workspace.config, vocabulary.book_words):
        f.cache_clear()


HEADER = "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext"


def tsv(paragraphs):
    """Tesseract-style TSV: one block per paragraph, one line per string."""
    rows, y = [HEADER], 100
    for b, lines in enumerate(paragraphs, 1):
        for n, line in enumerate(lines, 1):
            x = 100
            for k, word in enumerate(line.split(), 1):
                rows.append(f"5\t1\t{b}\t1\t{n}\t{k}\t{x}\t{y}\t{12 * len(word)}\t24\t95\t{word}")
                x += 12 * len(word) + 12
            y += 36
        y += 40
    return "\n".join(rows) + "\n"


@pytest.fixture
def make_book(ws):
    """make_book({1: ([["line", ...], ...], "annotation without the hash line")}): a prepared, annotated book."""
    from leafproof.draft import draft_hash, ocr_lines

    def make(pages, slug="book", meta="Title: A Book\nAuthor: Someone\nPrimary_Topics: [Tests]\ntags: [Tests]\n"):
        d = ws / "work" / slug
        for sub in ("ocr", "ann", "draft"):
            (d / sub).mkdir(parents=True, exist_ok=True)
        (d / "source.json").write_text(json.dumps({"pdf": "A Book.pdf"}), encoding="utf-8")
        (d / "meta.yaml").write_text(meta, encoding="utf-8")
        (d / "cv.json").write_text(json.dumps(
            {"pages": {str(fm): {"height": 3300} for fm in pages}, "duplicates": []}), encoding="utf-8")
        (d / "manifest.json").write_text(json.dumps(
            {"pdf": "A Book.pdf", "page_count": max(pages), "pages": sorted(pages),
             "blank_pages": sorted(set(range(1, max(pages) + 1)) - set(pages))}), encoding="utf-8")
        for fm, (text, ann) in pages.items():
            (d / "ocr" / f"{fm:04d}.tsv").write_text(tsv(text), encoding="utf-8")
            (d / "ocr" / f"{fm:04d}.txt").write_text("\n".join(ln for p in text for ln in p), encoding="utf-8")
            (d / "ann" / f"{fm:04d}.txt").write_text(f"# draft:{draft_hash(ocr_lines(slug, fm))}\n{ann}\n",
                                                     encoding="utf-8")
        return d
    return make
