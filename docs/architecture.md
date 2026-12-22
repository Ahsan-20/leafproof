# How it works

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="architecture-dark.png">
  <img src="architecture-light.png" alt="Read: every page of the PDF becomes an image, and PaddleOCR-VL, PP-OCRv6 and Tesseract read it. Review: code finishes the pages where they agree, Claude Code or you review the others. Build: code builds the book and checks it. A book that fails goes back to review.">
</picture>

Each book has a folder, `work/<book>/`, with one file per page and step. Finished files are kept, so you can stop a command and run it again.

## Read

`leafproof prep`

1. Every page of the PDF becomes an image. Blank pages are skipped and sideways pages are turned.
2. Three engines read the image: PaddleOCR-VL, PP-OCRv6 and Tesseract. PP-DocLayout finds the titles, tables, pictures and footnotes.
3. The text of PaddleOCR-VL becomes the draft of the page, with numbered lines. Where another engine read something else, the draft gets a `# check` line.

If the GPU hangs, leafproof restarts the reader and goes on with the missing pages.

## Review

`leafproof describe`, `leafproof triage`

`describe` finds the title, the author and the printed contents. The contents decide how the headings are worded and which level they get.

`triage` sorts the pages. Plain pages on which the engines agree are finished by code. A page goes to review if it has

- a word or number the engines read differently, unless it's a case where PaddleOCR-VL is usually right
- a table, a footnote, an index or labels in a drawing
- a page number that doesn't fit the pages around it
- no title, although the contents say a chapter starts there

In addition, 5% of the plain pages are reviewed at random. `leafproof stats` shows what reviewers changed on them, so you can see how reliable the sorting is.

The reviewer compares the page with its image, writes the fixes and runs `leafproof check`. [Reviewing pages](annotations.md) lists the commands.

## Build

`leafproof build`

Code applies the fixes, joins paragraphs that run over two pages, and adds the links, heading ids and page numbers.

The final check prints PASS, or FAIL with the reasons. The files are written either way. `Report.md` lists what is worth a look.

## The code

| Part | Files in `src/leafproof/` |
|---|---|
| commands and folders | `cli`, `workspace` |
| page images, OCR, drafts | `prep`, `imaging`, `regions`, `vl_draft`, `witness`, `draft` |
| Docker and GPU | `runtime`, `container/`, `docker/` |
| contents and sorting | `describe`, `triage` |
| review | `review`, `page_check`, `verify`, `stats` |
| fixes to Markdown | `annotations`, `vocabulary` |
| book and final check | `assemble`, `audit`, `scan`, `gate` |

The Claude Code plugin is in `plugins/leafproof/`.
