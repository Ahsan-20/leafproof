# Output format

`leafproof build` writes three files per book: `<title>.md`, the same text as `<title>.txt`, and `<title>.json`.

## Header

```yaml
---
Title: "The Elements of Style"
Author: "William Strunk, Jr."
Edition: "Unknown Edition"
Total_Pages: 54
Primary_Topics: ["English usage", "Principles of composition", "Punctuation"]
tags: ["English_Language", "Style_Guide", "1920_Edition"]
---
```

`Total_Pages` is the last File-Marker in the book. Blank pages at the end of the PDF don't count.

## Page markers

```text
[Source: Book Page 11 / File-Marker {13}]
```

The marker stands before the text of its page. `Book Page` is the number printed in the book, `vii` in the front matter. A page that prints none gets the number its neighbors imply, or one of three words: `Frontmatter` before the first number, `Backmatter` after the last, `Unnumbered` in between. `File-Marker` is the page of the PDF, counted from 1. Pages without text have no marker; the report lists them.

## Headings and ids

| Printed | Markdown | Id |
|---|---|---|
| book title | `# Title {#title}` | `title`, once at the top |
| part | `# Part I: Title {#part-1}` | `part-1` |
| chapter | `## Chapter 1: Title {#ch-1}` | `ch-1` |
| appendix | `## Appendix A: Title {#app-a}` | `app-a` |
| section | `### Title {#sec1-2}` | `sec1-2`: the second section of chapter 1 |

Other headings get a short id made from their title. An id occurs once in a book.

Pandoc and MkDocs (with the `attr_list` extension) understand `{#id}`, so the links work there. GitHub shows it as plain text and doesn't follow the links.

## Contents

The printed contents become one table, in the book's order:

```text
| Ch | Title | Page |
|---|---|---|
| 1 | [Chapter 1: First Steps](#ch-1) | 1 |
|  | [Tools](#sec1-1) | 2 |
| App A | [Appendix A: Sizes](#app-a) | 3 |
```

An entry whose heading cannot be found fails the final check. A book without printed contents gets none; the report says so.

## Footnotes

A mark in the text is `[^1]`, numbered through the book. The note carries its page:

```text
[^1]: [Source: Book Page 41 / File-Marker {47}] The text of the note.
```

If the book prints no note for a mark, the mark is removed and listed in the report. A note without a mark stays in the text.

## The .json file

- the fields of the header
- `headings`: `id`, `title`, `level`, `file_marker` and `book_page` of every heading
- `pages`: `file_marker` and `book_page` of every page with text

## The final check

`leafproof build` prints PASS or FAIL. Among the things that fail a book:

- a contents entry without a target, a link to a missing id, or an id used twice
- pages out of order
- a footnote without its mark, or a mark without its note
- a block of text that appears twice
- a sentence cut in half
- OCR debris such as stray symbols
