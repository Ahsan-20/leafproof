import json
from pathlib import Path

import pytest

from leafproof import cli
from leafproof.describe import toc_level, toc_page, toc_style
from leafproof.scan import JUNK
from leafproof.stats import severity
from leafproof.vocabulary import join_lines
from leafproof.workspace import slugify

REPO = Path(__file__).parent.parent


def lines(*text):
    return [{"n": i, "text": t} for i, t in enumerate(text, 1)]


def test_contents_page_is_read():
    rows = toc_page(lines("CONTENTS", "PAGE", "Preface . . . . vii", "Chapter 1", "First Steps ..... 1", "Tools 12"), False)
    assert rows == [("Preface", "vii"), ("Chapter 1 First Steps", "1"), ("Tools", "12")]
    assert [toc_level(t, "arabic") for t, _ in rows] == [1, 1, 2]


def test_contents_with_roman_chapters_and_tight_dots():
    rows = toc_page(lines("CONTENTS", "I. INTRODUCTORY.....5", "II. RULES", "OF USAGE.....7", "1. Form the possessive.",
                          "2. In a series of terms, use a comma", "after each .....7", "3. Omit needless words.....24"), False)
    assert rows == [("I. INTRODUCTORY", "5"), ("II. RULES OF USAGE", "7"), ("1. Form the possessive.", ""),
                    ("2. In a series of terms, use a comma after each", "7"), ("3. Omit needless words", "24")]
    style = toc_style([t for t, _ in rows])
    assert [toc_level(t, style) for t, _ in rows] == [1, 1, 2, 2, 2]


def test_ordinary_page_is_no_contents_page():
    assert not toc_page(lines("It began in 1908", "and it went on for years.", "Nobody knew why."), False)


@pytest.mark.parametrize("texts, joined", [
    (["a busi-", "ness plan"], "a business plan"),
    (["a well-", "known rule"], "a well-known rule"),
    (["not-yet-", "boring"], "not-yet-boring"),
    (["a worm-", "driven saw"], "a worm-driven saw"),
    (["six-", "ty-second rule"], "sixty-second rule"),
    (["back-", "to-back"], "back-to-back"),
    (["on-", "the-job"], "on-the-job"),
])
def test_line_end_hyphens(ws, texts, joined):
    assert join_lines(texts, "book") == joined


def test_severity():
    assert severity([]) == "none"
    assert severity(["H3 4"]) == "format"
    assert severity(["F 3: teh -> the"]) == "minor"
    assert severity(["F 3: 12 -> 72"]) == "major"


def test_slugify():
    assert slugify("The Elements of Style (1920)") == "the-elements-of-style-1920"


def test_workspace_commands(ws, tmp_path, capsys):
    assert cli.main(["init", str(tmp_path / "library")]) == 0
    (tmp_path / "My Book.pdf").write_bytes(b"%PDF-1.4")
    assert cli.main(["add", str(tmp_path / "My Book.pdf")]) == 0
    assert cli.main(["status"]) == 0
    assert "my-book" in capsys.readouterr().out


def test_plugin_files_agree():
    market = json.loads((REPO / ".claude-plugin" / "marketplace.json").read_text(encoding="utf-8"))
    root = REPO / market["plugins"][0]["source"]
    plugin = json.loads((root / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
    from leafproof import __version__
    assert plugin["version"] == __version__
    skill = (root / "skills" / "convert" / "SKILL.md").read_text(encoding="utf-8")
    for agent in (root / "agents").glob("*.md"):
        assert f"leafproof:{agent.stem}" in skill


@pytest.mark.parametrize("text, junk", [
    ("¹Topic sentence. ²The meaning made clearer.", False), ("3.6 x 10¹³", False), ("1¹⁄₁₆ inch", False), ("89¢", False),
    ("house¹", True), ("¹ Hammer", True), ("¢ Hammer", True),
])
def test_ocr_debris(text, junk):
    assert bool(JUNK.search(text)) == junk
