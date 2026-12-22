from leafproof.annotations import parse_ann, parse_nums, render

PAGE = [["A BOOK 12"], ["The first para-", "graph runs over two Iines."], ["Another paragraph."]]


def test_parse_nums():
    assert parse_nums("1,4-6") == [1, 4, 5, 6]


def test_parse_commands():
    a = parse_ann("# draft:0123abcd\n@@PAGE 12\nD 1,2\nH2 3,4 = Chapter 1: Start\nF 5: teh -> the\nM 7-8 > 0\n")
    assert a["draft"] == "0123abcd" and a["page"] == "12" and a["drop"] == {1, 2}
    assert a["heads"][3] == (2, "Chapter 1: Start", [4])
    assert a["fix"] == [(5, "teh", "the")] and a["moves"] == [([7, 8], 0)]


def test_table_gets_its_separator_row():
    assert parse_ann("T 1-2\n| a \\| b | c |\n| 1 | 2 |")["tables"] == [([1, 2], ["| a \\| b | c |", "|---|---|", "| 1 | 2 |"])]
    assert parse_ann("T 1-2\n| a | b |\n|---|---|\n| 1 | 2 |")["tables"][0][1][1:] == ["|---|---|", "| 1 | 2 |"]


def test_unknown_command_is_flagged():
    assert parse_ann("Z 4")["flags"]


def test_render_drops_joins_and_fixes(make_book):
    make_book({1: (PAGE, "@@PAGE 12\nD 1\nF 3: Iines -> lines")})
    assert render("book", 1) == "@@PAGE 12\n\nThe first paragraph runs over two lines.\n\nAnother paragraph.\n"


def test_moves_change_the_order_without_retyping(make_book):
    make_book({1: (PAGE, "@@PAGE 12\nD 1\nF 3: Iines -> lines\nM 4 > 0")})
    md = render("book", 1)
    assert md.index("Another paragraph.") < md.index("The first paragraph")


def test_stale_annotation_and_bad_lines_are_reported(make_book):
    d = make_book({1: (PAGE, "@@PAGE 12\nD 99\nF 2: missing -> found")})
    assert "bad line number in D: 99" in render("book", 1)
    assert "fix not applied" in render("book", 1)
    p = d / "ann" / "0001.txt"
    p.write_text("# draft:00000000\n@@PAGE 12\n", encoding="utf-8")
    assert "stale annotation" in render("book", 1)


def test_page_text_never_becomes_a_heading(make_book):
    make_book({1: ([["#1 bestseller"]], "@@PAGE none")})
    assert "\\#1 bestseller" in render("book", 1)
