# Contributing

Bug reports are most useful with the output of `leafproof doctor`, the command you ran and, for a wrong page, what `leafproof show <book> <page>` prints. Please don't attach pages of books in copyright. A short description or a page from a public-domain book is enough.

To work on the code:

```sh
pip install -e ".[dev]"
ruff check .
pytest
```

The tests need no GPU, Docker or Tesseract.

A few rules keep the results reliable:

- Fix a problem for every book. There are no switches for a single one. Add a test with the smallest page that shows the problem.
- Every flagged page costs a review. Before you add a reason to flag pages, look at `leafproof stats` to see how often the existing reasons led to a real change.
- Links, ids and page markers are always built by code, never by a reviewer or a model.
