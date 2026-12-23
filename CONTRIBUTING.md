# Contributing

```bash
git clone https://github.com/madhav921/Card-Statement-Analyser
cd Card-Statement-Analyser
pip install -e ".[dev]"
pytest
```

## Never share a real statement

Do not attach a statement, a screenshot of one, or its transactions to an issue or pull request, even with parts blacked out. Describe the layout in words, or use invented data as `tests/fixtures/make_statements.py` does.

## Add or fix a bank

1. Look at a parser in `src/stmtforge/parsers`, such as `hdfc_parser.py`.
2. Add an invented statement with the same layout to `tests/fixtures/make_statements.py`.
3. Add a test that checks the transactions and the total.

A new bank stays marked "beta" until it has read real statements correctly.

## Correct a card

Card rules live in [stmtforge-cards-db](https://github.com/madhav921/stmtforge-cards-db). Include a link to the bank's own page.

## Keep it small

StmtForge has no accounts, storage or network calls, and few dependencies. Please open an issue before adding any of those.
