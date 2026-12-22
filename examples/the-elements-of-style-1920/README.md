# The Elements of Style (1920)

The files leafproof made from the 1920 edition, after a review with the Claude Code plugin. I corrected two things by hand: the page number of the contents page, and the header rows of some example tables.

| File | Contents |
|---|---|
| [the-elements-of-style-1920.md](the-elements-of-style-1920.md) | the book |
| [the-elements-of-style-1920.txt](the-elements-of-style-1920.txt) | the same text, for tools that only take text |
| [the-elements-of-style-1920.json](the-elements-of-style-1920.json) | every heading and page |
| [Report.md](Report.md) | what the checks say about it |
| [page-0026.png](page-0026.png) | one scanned page, to compare |

GitHub doesn't support the `{#id}` marks behind the headings. They show up as text here, and the links in the contents table don't jump. [Output format](../../docs/output-format.md#headings-and-ids) names tools where they work.

**Source:** William Strunk Jr., *The Elements of Style*, Harcourt, Brace and Company, New York, 1920. Public domain in the United States. Scan by Cornell University Library, [Internet Archive cu31924014450716](https://archive.org/details/cu31924014450716).

To convert it yourself, download the PDF from that page and run `/leafproof:convert <file>`, or the commands in the [main README](../../README.md#convert-a-book). Agents don't make exactly the same choices twice, so expect small differences.
