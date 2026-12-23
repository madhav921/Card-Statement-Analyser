"""StmtForge MCP server.

Runs on the user's computer over stdio. It reads statement PDFs from disk,
keeps nothing, and makes no network calls. What a tool returns does go to the
AI app that called it.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated, Any, Callable

import anyio
from pydantic import Field

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

from stmtforge.mcp import service

INSTRUCTIONS = """\
StmtForge parses Indian credit card statement PDFs (HDFC, ICICI, SBI, Axis,
Kotak, Yes/Kiwi, CSB/Jupiter, Federal/Scapia, IDFC FIRST) into categorised
transactions, and recommends credit cards using the user's real spend.

Typical flow: parse_statement → summarize_spend → recommend_cards or
optimize_card_portfolio. Pass the `transactions` array returned by
parse_statement straight into the analysis tools. If the user has no
statement, ask for rough monthly spend per category and use
`monthly_category_spend` instead. Amounts are in INR. Card rules come from a
public, versioned database; always mention that terms change and the user
should verify on the issuer's site before applying.
"""

READ_ONLY = ToolAnnotations(readOnlyHint=True, destructiveHint=False,
                            idempotentHint=True, openWorldHint=False)

Transactions = Annotated[
    list[dict[str, Any]] | None,
    Field(description="Transactions as returned by parse_statement: objects with "
                      "date (YYYY-MM-DD), description, amount (INR), type "
                      "('debit'|'credit') and optional category."),
]
CategorySpend = Annotated[
    dict[str, float] | None,
    Field(description="Alternative to transactions: monthly INR spend per category, "
                      "e.g. {\"Food & Dining\": 6000, \"Shopping\": 8000, \"Travel\": 3000}. "
                      "Categories: Food & Dining, Groceries, Shopping, Travel, Transport, "
                      "Utilities, Entertainment, Subscriptions, Health, Insurance, Others."),
]
Passwords = Annotated[
    list[str] | None,
    Field(description="Candidate PDF passwords to try (e.g. name+DOB combos the "
                      "issuer uses). Never stored."),
]


def build_server() -> MCPServer:
    server = MCPServer(
        name="stmtforge",
        title="StmtForge – credit card statements & card optimiser (India)",
        instructions=INSTRUCTIONS,
        website_url="https://stmtforge.vercel.app",
        version=_version(),
    )

    async def run(fn: Callable, *args, **kwargs):
        try:
            result = await anyio.to_thread.run_sync(lambda: fn(*args, **kwargs))
            return json.loads(json.dumps(result, default=str))
        except service.StmtForgeError as exc:
            raise ToolError(str(exc)) from exc

    # ── Parsing ──────────────────────────────────────────────────────────────

    @server.tool(annotations=READ_ONLY)
    async def parse_statement(
        pdf_path: Annotated[str, Field(description="Absolute path to a statement PDF on this computer.")],
        passwords: Passwords = None,
        bank: Annotated[str | None, Field(description="Bank key if known (see list_supported_banks); auto-detected otherwise.")] = None,
    ) -> dict:
        """Parse one credit card statement PDF from disk into categorised transactions plus a spend summary. Runs fully offline."""
        return await run(service.parse_statement_file, pdf_path, passwords, bank)

    @server.tool(annotations=READ_ONLY)
    async def parse_statement_folder(
        folder_path: Annotated[str, Field(description="Folder containing statement PDFs (searched recursively).")],
        passwords: Passwords = None,
        max_files: Annotated[int, Field(ge=1, le=200)] = 50,
    ) -> dict:
        """Parse every PDF in a folder and return all transactions combined, with a per-file status list."""
        return await run(_parse_folder, folder_path, passwords, max_files)

    # ── Analysis ─────────────────────────────────────────────────────────────

    @server.tool(annotations=READ_ONLY)
    async def summarize_spend(
        transactions: Annotated[list[dict[str, Any]], Field(description="Transactions as returned by parse_statement.")],
        months: Annotated[int | None, Field(ge=1, le=60, description="Months covered; inferred from dates if omitted.")] = None,
    ) -> dict:
        """Totals by category, by month and top merchants for a list of transactions."""
        return await run(service.summarize_spend, transactions, months)

    @server.tool(annotations=READ_ONLY)
    async def recommend_cards(
        transactions: Transactions = None,
        monthly_category_spend: CategorySpend = None,
        max_annual_fee: Annotated[int | None, Field(ge=0, description="Only cards with annual fee ≤ this (INR).")] = None,
        free_only: bool = False,
        goal: Annotated[str | None, Field(description="Optional card tag filter: cashback, travel, lounge, miles, premium, fuel...")] = None,
        top_n: Annotated[int, Field(ge=1, le=20)] = 5,
    ) -> dict:
        """Rank Indian credit cards by net annual value (rewards minus fees, with caps, fee waivers and milestones) for the user's actual spend."""
        return await run(service.recommend_cards, transactions,
                         monthly_category_spend, max_annual_fee=max_annual_fee,
                         free_only=free_only, goal=goal, top_n=top_n)

    @server.tool(annotations=READ_ONLY)
    async def optimize_card_portfolio(
        transactions: Transactions = None,
        monthly_category_spend: CategorySpend = None,
        n_cards: Annotated[int, Field(ge=1, le=6, description="How many cards the user is willing to hold.")] = 2,
        max_annual_fee_per_card: Annotated[int | None, Field(ge=0)] = None,
        free_only: bool = False,
        candidate_card_ids: Annotated[list[str] | None, Field(description="Restrict to these card ids, e.g. the cards the user already holds.")] = None,
    ) -> dict:
        """Find the best combination of N cards and which card to use for each spend category."""
        return await run(service.optimize_portfolio, transactions,
                         monthly_category_spend, n_cards=n_cards,
                         max_annual_fee_per_card=max_annual_fee_per_card,
                         free_only=free_only, candidate_card_ids=candidate_card_ids)

    @server.tool(annotations=READ_ONLY)
    async def compare_cards(
        card_ids: Annotated[list[str], Field(min_length=1, max_length=6, description="Card ids from list_cards.")],
        transactions: Transactions = None,
        monthly_category_spend: CategorySpend = None,
    ) -> dict:
        """Compare specific cards side by side on the user's spend, with a per-category reward breakdown."""
        return await run(service.compare_cards, card_ids,
                         transactions, monthly_category_spend)

    @server.tool(annotations=READ_ONLY)
    async def best_card_for_purchase(
        description: Annotated[str, Field(description="Merchant or purchase, e.g. 'Swiggy order' or 'MakeMyTrip flight'.")],
        amount: Annotated[float | None, Field(ge=0, description="Purchase amount in INR.")] = None,
        category: Annotated[str | None, Field(description="Override the auto-detected category.")] = None,
        my_card_ids: Annotated[list[str] | None, Field(description="Cards the user holds (ids from list_cards).")] = None,
    ) -> dict:
        """Which card to swipe for a purchase: the best of the user's own cards and the best in the market."""
        return await run(service.best_card_for_purchase, description, amount,
                         category, my_card_ids)

    # ── Catalogue ────────────────────────────────────────────────────────────

    @server.tool(annotations=READ_ONLY)
    async def list_supported_banks() -> list[dict]:
        """Banks with a dedicated statement parser."""
        return await run(service.supported_banks)

    @server.tool(annotations=READ_ONLY)
    async def list_cards(
        issuer: str | None = None,
        max_annual_fee: Annotated[int | None, Field(ge=0)] = None,
        tag: str | None = None,
    ) -> list[dict]:
        """List cards in the rules database (id, issuer, fees, tags, last_verified)."""
        return await run(service.list_cards, issuer, max_annual_fee, tag)

    @server.tool(annotations=READ_ONLY)
    async def get_card_rules(card_id: str) -> dict:
        """Full reward rules for one card: earn rates per category, caps, merchant overrides, fee waiver and milestones."""
        return await run(service.get_card, card_id)

    # ── Prompt ────────────────────────────────────────────────────

    @server.prompt(title="Analyse my credit card statement")
    def analyse_statement(statement_hint: str = "my latest statement") -> str:
        """Walk through parsing a statement, summarising spend and picking cards."""
        return (
            f"Parse {statement_hint} with parse_statement (ask me for the PDF password "
            "if it fails). Then summarise where my money went with summarize_spend, "
            "recommend the top 3 cards with recommend_cards, and show the best 2-card "
            "combination with optimize_card_portfolio. Present INR amounts, flag fee "
            "waivers and caps, and remind me to verify terms on the issuer's site."
        )

    return server


# ── helpers ──────────────────────────────────────────────────────────────────

def _version() -> str:
    try:
        from importlib.metadata import version
        return version("stmtforge")
    except Exception:
        return "dev"


def _parse_folder(folder_path: str, passwords, max_files: int) -> dict:
    folder = Path(folder_path).expanduser()
    if not folder.is_dir():
        raise service.StmtForgeError(f"Folder not found: {folder}")
    pdfs = sorted(folder.rglob("*.pdf"))[:max_files]
    files, transactions, seen = [], [], set()
    for pdf in pdfs:
        try:
            res = service.parse_statement_file(pdf, passwords)
        except service.StmtForgeError as exc:
            files.append({"file": pdf.name, "error": str(exc)})
            continue
        entry = {"file": pdf.name, "bank": res["bank"], "transactions": res["transaction_count"],
                 "totals_check": res["reconciliation"]["status"], "warnings": res["warnings"]}
        # The same statement is often saved twice; count it once.
        key = json.dumps(res["transactions"], sort_keys=True, default=str)
        if key in seen:
            entry["duplicate"] = True
        else:
            seen.add(key)
            transactions.extend({**t, "bank": res["bank"]} for t in res["transactions"])
        files.append(entry)
    return {
        "files": files,
        "transaction_count": len(transactions),
        "transactions": transactions,
        "summary": service.summarize_spend(transactions) if transactions else None,
    }
