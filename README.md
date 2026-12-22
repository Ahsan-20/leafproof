# leafproof

PDF to Markdown for scanned books, with page numbers you can cite.

[![tests](https://github.com/Ahsan-20/leafproof/actions/workflows/test.yml/badge.svg)](https://github.com/Ahsan-20/leafproof/actions/workflows/test.yml)
[![license](https://img.shields.io/badge/license-Apache--2.0-blue)](LICENSE)

leafproof reads the PDF of a scanned book on your own computer and writes it as one clean Markdown file. Every page keeps its page number, so you can check any quote against the scan. The contents and the footnotes are linked.

## What you get

| File | Contents |
|---|---|
| `<title>.md` | the book |
| `<title>.txt` | the same text, for tools that don't take `.md` |
| `<title>.json` | a list of all headings and pages |
| `Report.md` | the result of the final check and anything worth a look |

See the [example](#example) below.

## How it works

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/architecture-dark.png">
  <img src="docs/architecture-light.png" alt="Read: every page of the PDF becomes an image, and PaddleOCR-VL, PP-OCRv6 and Tesseract read it. Review: code finishes the pages where they agree, Claude Code or you review the others. Build: code builds the book and checks it. A book that fails goes back to review.">
</picture>

Three OCR engines read every page. If they agree and the page is plain text, it's done. Pages with a doubt, a table or footnotes are reviewed by Claude or by you.

A reviewer doesn't retype the page. They fix it with short commands:

```text
H3 1                    line 1 is a heading
TA 3-21                 lines 3 to 21 are a table
F 9: rnore -> more      fix a word in line 9
D 24                    delete line 24
```

The commands are saved in a small text file for each page, so you can see and undo every change. [More about how it works](docs/architecture.md)

## Limits

- Only English books.
- Italics are lost, and so is most bold text.
- Pictures are left out. Their captions stay.
- It doesn't work for handwriting, sheet music or newspapers.
- The final check finds broken links, missing notes and common OCR errors. It can't promise that every word is right.

## What you need

- Windows 11 or Linux (tested only on Windows so far)
- an NVIDIA GPU with 8 GB of memory
- 35 GB of free disk space
- Python 3.11 or newer
- [Docker](https://docs.docker.com/get-started/get-docker/). On Linux, also the [NVIDIA Container Toolkit](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/install-guide.html)
- [Tesseract 5](https://tesseract-ocr.github.io/tessdoc/Installation.html) with the `eng` and `osd` language data
- [Claude Code](https://code.claude.com/docs), if you want Claude to review pages. It has to run on the same computer, not on the web.

## Install

```sh
pip install git+https://github.com/Ahsan-20/leafproof
leafproof init my-library
cd my-library
leafproof setup
leafproof doctor
```

`setup` downloads the OCR models, which takes a while. `doctor` tells you if anything is missing.

To review with Claude, add the plugin:

```sh
claude plugin marketplace add Ahsan-20/leafproof
claude plugin install leafproof@leafproof
```

## Convert a book

### With Claude

Start Claude Code in your library folder and type:

```text
/leafproof:convert path/to/book.pdf
```

Claude does the rest and tells you if something is still open. The pages it reviews are sent to Claude.

### Without Claude

```sh
leafproof add path/to/book.pdf
leafproof prep
leafproof describe
leafproof triage
leafproof build --use-proposals
```

Your book stays on your computer. Without a review, expect more mistakes in headings, footnotes and tables. `output/Report.md` lists the pages to look at, and [Reviewing pages](docs/annotations.md) shows how to fix them.

You can stop at any time. Run the same command again to continue.

Please convert only books you have the right to copy.

## Example

[The Elements of Style](examples/the-elements-of-style-1920) by William Strunk (1920) is included as a whole converted book.

A piece of a scanned page, with two columns and lines that run over:

<img src="docs/sample-scan.png" width="600" alt="Part of a scanned page: a sentence and a list of phrases in two columns, some of them running over two lines">

The same piece in the finished file, as a proper table:

```markdown
In especial the expression the fact that should be revised out of every sentence in which it occurs.

[Source: Book Page 24 / File-Marker {26}]

|  |  |
|---|---|
| owing to the fact that | since (because) |
| in spite of the fact that | though (although) |
| call your attention to the fact that | remind you (notify you) |
| I was unaware of the fact that | I was unaware that (did not know) |
| the fact that he had not succeeded | his failure |
| the fact that I had arrived | my arrival |
```

The whole book, converted with one command on a laptop with an RTX 4060:

| Measure | Result |
|---|---|
| Pages | 58 |
| Reading | about 5 minutes |
| Reading, review and build | about 10 minutes |
| Pages reviewed by Claude | 48 |
| Claude Sonnet, at API prices | about $2 |
| Linked contents entries | 25 of 25 |

This book prints many examples side by side, so most pages were reviewed. Plain prose needs less.

## Commands

| Command | What it does |
|---|---|
| `init`, `setup`, `doctor` | create a library, install the OCR models, check the installation |
| `add`, `prep`, `describe`, `triage`, `build` | convert a book, in this order |
| `status` | show how far each book is |
| `tasks`, `check` | list the pages to review, check your fixes |
| `show`, `find` | show a page, search the text |
| `stats` | show what the reviews changed |
| `clean` | delete the page images of finished books |

`leafproof <command> --help` explains the options.

## Guides

- [How it works](docs/architecture.md): each step in more detail
- [Reviewing pages](docs/annotations.md): fix pages by hand
- [Output format](docs/output-format.md): page markers, headings, footnotes and the `.json` file
- [Configuration](docs/configuration.md): settings, GPU trouble and disk space

## Contributing

Bug reports and pull requests are welcome. See [CONTRIBUTING.md](CONTRIBUTING.md).

## License

[Apache 2.0](LICENSE). The OCR models and other tools have their own licenses, listed in [NOTICE](NOTICE).
