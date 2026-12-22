---
name: convert
description: Convert a scanned book (PDF) to citable Markdown with leafproof. Runs the local pipeline, has agents set up the book and review only the flagged pages, and builds the finished files. Use when the user wants a scanned book or a book PDF turned into Markdown, or asks to continue, review or finish a leafproof book.
argument-hint: "[book.pdf | book name]"
allowed-tools: Bash(leafproof *), PowerShell(leafproof *), Read, Glob, Agent
---

# Convert a book with leafproof

Book: $ARGUMENTS

The local program does the reading, the structure and the checks. Agents only look at page images and write short annotation files. You run the steps and never edit page text yourself.

Run every `leafproof` command alone, not chained with others, from the workspace folder: chained commands can be refused.

Every step resumes, so start with `leafproof status` and continue where the book stands. If the command is missing, point the user to the install steps in the leafproof README and stop. If there is no workspace, ask before you create one with `leafproof init`.

## 1. Prepare

1. `leafproof doctor`. Fix nothing yourself: report a line marked MISSING and stop. Missing images need `leafproof setup`, which takes about 35 GB of disk space: ask first.
2. `leafproof add <file.pdf>`, unless the book is known. It prints the book's short name.
3. `leafproof prep <book>` as a background command: a few seconds per page. It resumes after an interruption.

## 2. Set up the book

Launch one `leafproof:book-setup` agent:

```text
Set up the book '<book>'. Workspace: <absolute path of the folder with leafproof.toml>. Book folder: work/<book>/.
```

When it is done, compare the rows in `work/<book>/ann/*.txt` with the images of the contents pages (`work/<book>/view/NNNN.png`) yourself: every link in the result depends on them. Fix a wrong row with a second message to the agent.

## 3. Triage

`leafproof triage <book>` annotates the clean pages and says how many need a review. Tell the user that number and the number of review tasks (8 pages each, roughly 60,000 tokens per task) before the first review of a book with more than 5 tasks.

## 4. Review

`leafproof tasks <book> --json` lists the open tasks. Launch one `leafproof:page-reviewer` agent per task, at most 3 at the same time, each with:

```text
Review pages of the book '<book>'. Workspace: <absolute path>. Your task file: work/<book>/tasks/<r1>.txt. Your pages: <pages>.
```

Run the first task alone. Look at two of its pages with `leafproof show <book> <page>` and compare them with their images. If they are right, launch the rest. When agents finish, run `leafproof tasks <book> --json` again: a task stays listed until all its pages are written.

## 5. Build

`leafproof build <book>`, then:

- **FAIL**, or the user wants the last doubts settled: `leafproof tasks <book> --recheck --json` once, review those tasks the same way, and build again. Do this one time. What is still open then is reported, not repeated.
- **PASS**: compare five pages that code finished alone with their images; `leafproof show <book> <page>` prints a page. Choose a chapter opening, a dense page, and pages with examples, lists or side-by-side text. If something is wrong, look for the same thing on similar pages, then run `leafproof tasks <book> --add <pages> --why "<what looks wrong>" --json` once, review those tasks and build again.

## 6. Report

Tell the user in a few lines: the gate result, where the files are (`output/`), how many pages were reviewed, and everything listed in `output/Report.md` that is not perfect. Never call a book finished when the gate says FAIL.
