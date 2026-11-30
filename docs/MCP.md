# StmtForge MCP server

StmtForge lets AI assistants (Claude, Cursor, VS Code, any MCP client) parse
Indian credit card statements and recommend cards from real spend. There are
three ways to run it.

## 1. Free and local (open source)

Everything runs on your machine; statements never leave it.

```bash
pip install "stmtforge[mcp]"
stmtforge init            # once: fetches the card rules database into ./data/cards
```

**Claude Code**
```bash
claude mcp add stmtforge -e STMTFORGE_PROJECT_DIR=$PWD -- stmtforge mcp
```

**Claude Desktop**: in `claude_desktop_config.json`:
```json
{
  "mcpServers": {
    "stmtforge": {
      "command": "stmtforge-mcp",
      "env": {"STMTFORGE_PROJECT_DIR": "/path/to/your/stmtforge/project"}
    }
  }
}
```

Instead of `STMTFORGE_PROJECT_DIR`, you can point `STMTFORGE_CARDS_DIR` at a
checkout of [stmtforge-cards-db](https://github.com/madhav921/stmtforge-cards-db)
`rules/cards`.

Local tools: `parse_statement` (path on disk), `parse_statement_folder`,
`get_saved_transactions` (from `stmtforge run`'s database), `summarize_spend`,
`recommend_cards`, `optimize_card_portfolio`, `compare_cards`,
`best_card_for_purchase`, `list_cards`, `get_card_rules`, `list_supported_banks`.

Try: *"Parse ~/Downloads/hdfc_oct.pdf (password is my name+DDMM) and tell me which
2 cards I should hold."*

## 2. StmtForge Cloud (hosted, per user)

Add `https://YOUR-DOMAIN/mcp` as a custom connector in Claude (Settings →
Connectors), sign in with Google, and approve. Statements uploaded on the website
or the Android app are available to Claude, and the other way round. Tools act on
your own account: `get_account`, `upload_statement`, `list_statements`,
`get_transactions`, `spend_summary`, `recommend_cards`, `optimize_card_portfolio`,
`compare_cards`, `best_card_for_purchase`, `get_my_cards`, `set_my_cards`,
`delete_statement`, `list_cards`, `get_card_rules`.

Clients without OAuth can send a personal API token (App → Connect) as
`Authorization: Bearer sft_…`.

Plans: Free (5 statements and 30 analyses a month) and Pro (₹199/month: 100 and
1,000). Summaries, lookups and best-card checks are always free. Architecture and
deployment are in [CLOUD.md](CLOUD.md).

## 3. Apify marketplace (pay per event)

`.actor/` packages the stateless server as an Apify Actor in Standby mode. Apify
handles authentication and billing; nothing is stored.

```bash
npm i -g apify-cli && apify login && apify push
```

Then, in Apify Console: Actor → Publication → Monetization → **Pay per event**, and
paste `.actor/pay_per_event.json` (suggested $0.03 per statement parse and $0.01 per
analysis). Enable Standby. Clients connect to
`https://<user>--stmtforge-mcp.apify.actor/mcp` with their Apify token.

## Notes

- Card rules are public and versioned, with a `last_verified` date per card. Issuers
  change terms, so results are estimates, not financial advice.
- Fuel, EMIs and fees, rent and card payments are excluded from reward
  calculations; the rules database doesn't model them, and including them would
  overstate rewards.
