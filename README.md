# StmtForge

Read an Indian credit card statement on your own computer. See where the money went, check it against the bank's total, and compare cards on that spending.

```bash
pip install stmtforge
stmtforge
```

Your browser opens a page. Drop in the PDF your bank emailed you. That's it.

Needs Python 3.11 or newer. Want to look first? [Try the demo](https://stmtforge.vercel.app) with its sample statement.

## Use it from Claude or Cursor

The same install includes an MCP server.

```bash
claude mcp add stmtforge -- stmtforge mcp
```

For Claude Desktop, add this to `claude_desktop_config.json`:

```json
{ "mcpServers": { "stmtforge": { "command": "stmtforge", "args": ["mcp"] } } }
```

Then ask: *"Read ~/Downloads/nov.pdf (the password is …) and tell me where the money went."*

The PDF is read on your computer. The transactions it finds are sent to the AI app you asked, under that app's own privacy terms.

## Your data

- No account, database, cookies or tracking. StmtForge makes no network calls.
- The page answers only to your own computer (`127.0.0.1`), never to your network.
- The PDF is unlocked in a temporary file that is deleted at once. The password is not kept.
- Results live in the browser tab. Close it and they are gone. Use **Download CSV** to keep them.

## What it reads

| Bank | Status |
|---|---|
| SBI Card | Has read real statements |
| HDFC, ICICI, Axis, Kotak, Yes, IDFC FIRST, Federal (Scapia), CSB (Jupiter Edge) | Beta: tested on synthetic statements only |
| Others | A general-purpose reader tries, and says so |

Every result is compared with the total printed on the statement. If they differ, StmtForge tells you.

Card comparisons are estimates from rules for 30 cards. Banks change their terms, so check the bank's page before you apply. Not financial advice, and not connected with any bank.

## Options

| Command | What it does |
|---|---|
| `stmtforge` | Open the page |
| `stmtforge --port 9000` | Use another port |
| `stmtforge --no-browser` | Don't open the browser |
| `stmtforge mcp` | Run the MCP server |

Upgrading from 1.x: version 2 drops the folder pipeline, the saved SQLite history, the Gmail fetcher and the Streamlit dashboard. Files that 1.x created on your computer are left alone.

## Work on it

```bash
git clone https://github.com/madhav921/Card-Statement-Analyser
cd Card-Statement-Analyser
pip install -e ".[dev]"
pytest
```

To add a bank, see `src/stmtforge/parsers`. **Never attach a real statement to an issue or pull request.** Describe the layout, or use invented data as `tests/fixtures/make_statements.py` does.

[MIT licence](LICENSE)
