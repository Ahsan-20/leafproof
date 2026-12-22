# Reviewing pages

The text of a page comes from OCR, as numbered lines. You fix it with short commands, saved in one small text file per page. In file names, `ann` (annotation) stands for these commands.

| File in `work/<book>/` | What it is |
|---|---|
| `view/NNNN.png` | the page image |
| `draft/NNNN.txt` | the numbered lines, with `# check` where the engines disagree |
| `ann_auto/NNNN.txt` | suggested commands for a page to review |
| `ann/NNNN.txt` | the final commands; every page needs this file before you build |
| `tasks/*.txt` | the pages to review, with the reason for each |

To review by hand, look at the image, copy the suggestion to `ann/`, correct it, and run `leafproof check <book> --pages 12`. It lists what still looks wrong.

`leafproof tasks <book> --add 12,40-45 --why "..."` adds pages you found yourself.

Keep the first line as it is. It tells leafproof which draft the commands belong to.

## Commands

```text
# draft:1a2b3c4d                 first line, copied from the draft
@@PAGE 12                        printed page number (12, vii) or none
D 1,2,30                         drop running heads, page numbers, stamps, noise
H2 5                             line 5 is a heading: H1 part, H2 chapter or appendix, H3 section, H4 sub-section
H2 5,6 = Chapter 1: Title        a heading made of lines 5-6, with this text
H3 0 = Title                     a printed heading the draft lacks, at the top of the page
F 12: problerr -> problem        fix a misread in line 12; an empty right side deletes the word
M 12-15 > 30                     move lines 12-15 to just after line 30 (> 0 = top)
P 7                              line 7 starts a new paragraph
J 7                              line 7 continues the paragraph before it
B 3,5,7                          bullet items
Q 10-12                          a box or tip: block quote
K 7                              a bold label on its own line, not a heading
N 31-33                          footnotes; mark them in the text with F 12: years.4 -> years.[^4]
TA 2-55                          a table: code builds the grid from lines 2-55, line 2 is the header row
T 52-55                          a table written out: the grid follows, every row starting with |
C 18 = > **Chart: Title.** ...   the key facts of a chart, after line 18
R 14 = corrected line            replace a line with many misreads
A 14 = short text                a printed line the draft lacks, after line 14 (A 0 = top)
E                                the page prints nothing
FLAG reason                      something nobody could read or decide
```
