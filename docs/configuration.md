# Configuration

## leafproof.toml

`leafproof init` puts this file into your library folder. Every line is optional.

| Setting | Default | Meaning |
|---|---|---|
| `[tools] tesseract` | from `PATH` | full path of the Tesseract program |
| `[reader] image` | `leafproof-reader:0.1` | the reader image built by `leafproof setup` |
| `[reader] layout_batch` | `4` | pages per layout call; lower it if the GPU runs out of memory |
| `[reader] stall_seconds` | `240` | a reader without a new page for this long is restarted |
| `[prep] workers` | up to `8` | parallel Tesseract processes |

Run the commands in the library folder or a folder inside it. From anywhere else, set the environment variable `LEAFPROOF_HOME` to the library folder.

## The book's own settings

`leafproof describe` writes `work/<book>/meta.yaml`: title, author, edition, topics and tags. Correct it by hand if the title page was misread, then build again. These keys are optional:

```yaml
book_page_overrides: {12: "vii"}     # the printed number of PDF page 12
footnote_style: scoped               # [^ch3-4] instead of one count through the book
step_style: bold                     # steps printed like "5 LAY THE DECKING. text" get a bold title
diagram_labels: skip                 # leave out the labels inside drawings (set it before `prep`)
photo_heavy: true                    # a book of photos: expect little text on a page
notes: ["..."]                       # remarks for Report.md
```

## GPU trouble

The reader needs almost all of an 8 GB card. Close games and other programs that use the GPU first; `leafproof doctor` names those it can see.

After a crash, a driver reset or Ctrl+C, run `leafproof prep` again. Finished pages are kept. If the reader hangs on the same page every time, that page gets the text of Tesseract and is flagged for review.

## Disk space

The images and models take about 35 GB, stored by Docker. Page images are most of a book's own size; `leafproof clean` deletes them for finished books.

To uninstall the reader:

```sh
docker image rm leafproof-reader:0.1
docker volume rm leafproof-models leafproof-server-models
docker network rm leafproof
```
