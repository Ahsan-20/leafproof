import json

from leafproof.gate import build, gate_state, write_report

TOC = """@@PAGE none
TOC
| Level | Title | Page |
|---|---|---|
| 1 | Chapter 1: First Steps | 1 |
| 2 | Tools | 2 |
| 1 | Appendix A: Sizes | 3 |"""

BOOK = {
    1: ([["Contents"], ["Chapter 1: First Steps 1"], ["Tools 2"], ["Appendix A: Sizes 3"]], TOC),
    3: ([["CHAPTER 1"], ["FIRST STEPS"], ["Most projects end early.4"], ["4 A survey of 1908."]],
        "@@PAGE 1\nH2 1,2 = Chapter 1: First Steps\nF 3: early.4 -> early.[^4]\nN 4"),
    4: ([["Tools"], ["A saw and a square."]], "@@PAGE 2\nH3 1"),
    5: ([["APPENDIX A"], ["SIZES"], ["Name", "Width"]],
        "@@PAGE 3\nH2 1,2 = Appendix A: Sizes\nT 3-4\n| Name | Width |\n|---|---|\n| Board | 6 in. |"),
}


def test_book_is_built_and_passes(make_book, ws, capsys):
    make_book(BOOK)
    assert build("book"), capsys.readouterr().out
    md = (ws / "output" / "A Book.md").read_text(encoding="utf-8")
    assert "Total_Pages: 5" in md                                       # the last File-Marker, not a count
    assert "[Source: Book Page 1 / File-Marker {3}]" in md
    assert "## Chapter 1: First Steps {#ch-1}" in md
    assert "### Tools {#sec1-1}" in md
    assert "## Appendix A: Sizes {#app-a}" in md
    for target in ("ch-1", "sec1-1", "app-a"):
        assert f"](#{target})" in md
    assert "early.[^1]" in md and "[^1]: [Source: Book Page 1 / File-Marker {3}] A survey of 1908." in md
    assert (ws / "output" / "A Book.txt").read_text(encoding="utf-8") == md
    side = json.loads((ws / "output" / "A Book.json").read_text(encoding="utf-8"))
    assert [p["file_marker"] for p in side["pages"]] == [1, 3, 4, 5]
    assert "Final check: PASS" in write_report(["book"]).read_text(encoding="utf-8")


def test_missing_chapter_heading_fails_the_gate(make_book):
    pages = dict(BOOK)
    pages[5] = (BOOK[5][0], "@@PAGE 3")
    make_book(pages)
    assert not build("book")
    assert gate_state("book") == "FAIL"


def test_marker_without_a_note_is_removed_and_reported(make_book, ws):
    pages = dict(BOOK)
    pages[4] = ([["Tools"], ["A saw and a square.9"]], "@@PAGE 2\nH3 1\nF 2: square.9 -> square.[^9]")
    d = make_book(pages)
    assert build("book")
    assert "[^9]" not in (ws / "output" / "A Book.md").read_text(encoding="utf-8")
    assert json.loads((d / "report.json").read_text(encoding="utf-8"))["removed_footnotes"][0]["marker"] == "9"


def test_flagged_pages_block_the_build_until_reviewed(make_book, capsys):
    d = make_book(BOOK)
    (d / "ann_auto").mkdir()
    (d / "ann" / "0004.txt").rename(d / "ann_auto" / "0004.txt")
    try:
        build("book")
        raise AssertionError("built with an open page")
    except SystemExit as e:
        assert "wait for their review" in str(e)
    assert build("book", use_proposals=True)
    assert "1 not reviewed" in capsys.readouterr().out


def test_break_set_by_a_reviewer_is_no_cut_sentence(make_book):
    text = [["Such forms as a possessive are commonly replaced by"], ["the heel of the shoe, as it is printed here."]]
    pages = {**BOOK, 4: (text, "@@PAGE 2\nH3 0 = Tools\nP 2")}
    d = make_book(pages)
    assert build("book")
    p = d / "ann" / "0004.txt"
    p.write_text(p.read_text(encoding="utf-8").replace("@@PAGE", "# auto: by code\n@@PAGE"), encoding="utf-8")
    assert not build("book")


def test_requested_review(make_book, capsys):
    from leafproof.cli import main
    d = make_book(BOOK)
    assert main(["tasks", "book", "--add", "3-4", "--why", "lines run together"]) == 0
    assert "- 0004: requested: lines run together" in (d / "tasks" / "k1.txt").read_text(encoding="utf-8")
    assert "pages 3,4" in capsys.readouterr().out
