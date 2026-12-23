<div align="center">

<a href="https://stmtforge.vercel.app"><img src="https://raw.githubusercontent.com/madhav921/Card-Statement-Analyser/main/docs/images/banner.png" alt="StmtForge: see where your card money goes" width="100%"></a>

# StmtForge

**Read Indian credit card statements on your own computer. See where the money went, check it against the bank's total, and compare cards on what you really spend.**

[![PyPI](https://img.shields.io/pypi/v/stmtforge?color=e4c590&label=PyPI)](https://pypi.org/project/stmtforge/)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-3776ab)](https://www.python.org/downloads/)
[![Tests](https://github.com/madhav921/Card-Statement-Analyser/actions/workflows/tests.yml/badge.svg)](https://github.com/madhav921/Card-Statement-Analyser/actions/workflows/tests.yml)
[![Security](https://github.com/madhav921/Card-Statement-Analyser/actions/workflows/security.yml/badge.svg)](https://github.com/madhav921/Card-Statement-Analyser/actions/workflows/security.yml)
[![MIT licence](https://img.shields.io/badge/licence-MIT-2ea44f)](https://github.com/madhav921/Card-Statement-Analyser/blob/main/LICENSE)

[**Live demo**](https://stmtforge.vercel.app) · [Install](#install) · [Screenshots](#screenshots) · [Claude and Cursor](#use-it-from-claude-or-cursor) · [Privacy](#your-data) · [Supported banks](#supported-banks)

</div>

## Install

```bash
pip install stmtforge
stmtforge
```

Your browser opens a page. Drop in the PDF your bank emailed you. That's it: no account, no setup, no API keys.

Needs Python 3.11 or newer, on Windows, macOS or Linux. Want to look first? The [live demo](https://stmtforge.vercel.app) has a sample statement ready to try.

## What you get

| | |
|---|---|
| **Your spending, sorted** | Totals by category, merchant and month, what changed since last month, and charges that repeat |
| **A check on the numbers** | Every result is compared with the total printed on the statement. If they differ, you are told |
| **Cards compared on your spending** | 30 Indian cards ranked by estimated yearly value after fees, plus the best combination to hold |
| **Which card to use** | Type a merchant and an amount, and see which card earns the most |
| **Locked PDFs** | Opens password-protected statements. The password is not kept |
| **CSV export** | Take your transactions to Excel or Google Sheets |
| **An MCP server** | Ask Claude or Cursor about your statements in plain English |

## Screenshots

*All figures come from the invented sample statements that ship with StmtForge.*

**Spending**

<img src="https://raw.githubusercontent.com/madhav921/Card-Statement-Analyser/main/docs/images/spending.png" alt="Spending by category, merchant and month, with what stands out" width="100%">

**Cards compared on that spending**

<img src="https://raw.githubusercontent.com/madhav921/Card-Statement-Analyser/main/docs/images/cards.png" alt="Cards ranked by estimated yearly value, and the best combination of two" width="100%">

<table>
<tr>
<td width="68%"><b>Every transaction, searchable</b><br><br><img src="https://raw.githubusercontent.com/madhav921/Card-Statement-Analyser/main/docs/images/transactions.png" alt="Searchable list of transactions with categories"></td>
<td width="32%"><b>On a phone-sized screen</b><br><br><img src="https://raw.githubusercontent.com/madhav921/Card-Statement-Analyser/main/docs/images/phone.png" alt="The spending view on a narrow screen"></td>
</tr>
</table>

## Use it from Claude or Cursor

The same install includes an [MCP](https://modelcontextprotocol.io) server.

```bash
claude mcp add stmtforge -- stmtforge mcp
```

For Claude Desktop, add this to `claude_desktop_config.json`:

```json
{ "mcpServers": { "stmtforge": { "command": "stmtforge", "args": ["mcp"] } } }
```

Then ask: *"Read ~/Downloads/nov.pdf (the password is …) and tell me where the money went."*

| Tool | What it does |
|---|---|
| `parse_statement`, `parse_statement_folder` | Read one PDF, or a folder of them |
| `summarize_spend` | Spending by category, merchant and month |
| `recommend_cards`, `compare_cards`, `optimize_card_portfolio` | Rank, compare and combine cards |
| `best_card_for_purchase` | The card to use for one purchase |
| `list_supported_banks`, `list_cards`, `get_card_rules` | Look things up |

The PDF is read on your computer. The transactions it finds are sent to the AI app you asked, under that app's own privacy terms.

## Your data

- **Nothing is stored.** No account, database, cookies or tracking.
- **Nothing is sent.** StmtForge makes no network calls, and works with the internet switched off.
- **Only you can open it.** The page answers only to your own computer (`127.0.0.1`), never to your network.
- **Nothing is left behind.** The PDF is unlocked in a temporary file that is deleted at once. Results live in the browser tab: close it and they are gone.

The live demo is the one exception to "on your computer": files you add there are read on its server, then deleted. See [SECURITY.md](https://github.com/madhav921/Card-Statement-Analyser/blob/main/SECURITY.md) for the details.

## Supported banks

| Bank | Status |
|---|---|
| SBI Card | Has read real statements |
| HDFC, ICICI, Axis, Kotak, Yes, IDFC FIRST, Federal (Scapia), CSB (Jupiter Edge) | Beta: tested on synthetic statements only |
| Others | A general-purpose reader tries, and says so |

Card comparisons are estimates. Banks change their terms, so check the bank's page before you apply. Not financial advice, and not connected with any bank.

## How it works

1. **Unlock.** `pikepdf` opens the PDF with the password you typed.
2. **Read.** `pdfplumber` pulls out the text, and a parser written for that bank turns it into transactions. No AI model is involved, so the same PDF always gives the same answer.
3. **Check.** The transactions are added up and compared with the statement's own total.
4. **Analyse.** Purchases are sorted into categories and run through the reward rules of each card, with caps, exclusions and fees.

```text
src/stmtforge/
├── parsers/         one reader per bank, plus a general one
├── pdf_processing/  text extraction
├── suggestor/       reward rules, ranking and card combinations
├── data/cards/      the rules for each card, as YAML
├── web/             the local page
└── mcp/             the MCP server
```

The card rules are kept in [stmtforge-cards-db](https://github.com/madhav921/stmtforge-cards-db), where corrections are welcome.

## Options

| Command | What it does |
|---|---|
| `stmtforge` | Open the page |
| `stmtforge --port 9000` | Use another port |
| `stmtforge --no-browser` | Don't open the browser |
| `stmtforge mcp` | Run the MCP server |

Upgrading from 1.x? See the [changelog](https://github.com/madhav921/Card-Statement-Analyser/blob/main/CHANGELOG.md).

## Contributing

Bug reports, new banks and card corrections are welcome. Start with [CONTRIBUTING.md](https://github.com/madhav921/Card-Statement-Analyser/blob/main/CONTRIBUTING.md), and **never attach a real statement**.

## Licence

[MIT](https://github.com/madhav921/Card-Statement-Analyser/blob/main/LICENSE) © Madhav
