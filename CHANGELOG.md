# Changelog

## 2.0.0 (23 December 2026)

A simpler, private tool: one page, one MCP server, nothing stored.

- `stmtforge` opens a page where you drop in a PDF. There is no setup step or config file.
- The MCP server is part of the normal install: `stmtforge mcp`.
- Every result is checked against the total printed on the statement.
- The install is about 98 MB, down from about 508 MB.
- Corrected reward rules for Tata Neu Plus, Scapia and SBI Card Cashback.

**Removed since 1.x:** the folder pipeline (`stmtforge init` and `stmtforge run`), the saved SQLite history, the Gmail fetcher, the local AI model fallback and the Streamlit dashboard. Files that 1.x created on your computer are left alone.
