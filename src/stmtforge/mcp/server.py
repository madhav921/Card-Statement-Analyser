"""StmtForge MCP server.

Two modes share one set of tools (the hosted, account-based server lives in
:mod:`stmtforge.cloud`):

* **local** (free, open source) – runs over stdio on the user's machine.
  Reads statement PDFs straight from disk, can read the user's existing
  StmtForge database, and nothing ever leaves the machine.
* **public** – stateless Streamable HTTP for marketplaces such as Apify.
  Statements arrive as base64, are parsed in a temp dir deleted before the
  response is sent, and nothing is stored. Metered by the billing backend.
"""

from __future__ import annotations

import base64
import binascii
import json
import os
from pathlib import Path
from typing import Annotated, Any, Callable, Literal

import anyio
from pydantic import Field

from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

from stmtforge.mcp import service
from stmtforge.mcp.billing import (
    EVENT_ANALYSIS,
    EVENT_PARSE,
    Billing,
    BillingError,
    NoBilling,
)

# local: stdio on the user's machine, free. public: stateless HTTP without
# accounts (used for the Apify Actor); nothing is stored.
Mode = Literal["local", "public"]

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


def _tool_error(exc: Exception) -> ToolError:
    return ToolError(str(exc))


def build_server(mode: Mode = "local", billing: Billing | None = None) -> MCPServer:
    billing = billing or NoBilling()
    server = MCPServer(
        name="stmtforge",
        title="StmtForge – credit card statements & card optimiser (India)",
        instructions=INSTRUCTIONS,
        website_url="https://github.com/madhav921/Card-Statement-Analyser",
        version=_version(),
    )

    async def run(event: str | None, ctx: Context | None, fn: Callable, *args, **kwargs):
        headers = _headers(ctx)
        try:
            if event:
                await billing.check(event, headers)
            result = await anyio.to_thread.run_sync(lambda: fn(*args, **kwargs))
            if event:
                await billing.record(event, headers)
            return json.loads(json.dumps(result, default=str))
        except (service.StmtForgeError, BillingError) as exc:
            raise _tool_error(exc) from exc

    # ── Parsing ──────────────────────────────────────────────────────────────

    if mode == "local":
        @server.tool(annotations=READ_ONLY)
        async def parse_statement(
            pdf_path: Annotated[str, Field(description="Absolute path to a statement PDF on this computer.")],
            passwords: Passwords = None,
            bank: Annotated[str | None, Field(description="Bank key if known (see list_supported_banks); auto-detected otherwise.")] = None,
            ctx: Context = None,
        ) -> dict:
            """Parse one credit card statement PDF from disk into categorised transactions plus a spend summary. Runs fully offline."""
            return await run(None, ctx, service.parse_statement_file, pdf_path, passwords, bank)

        @server.tool(annotations=READ_ONLY)
        async def parse_statement_folder(
            folder_path: Annotated[str, Field(description="Folder containing statement PDFs (searched recursively).")],
            passwords: Passwords = None,
            max_files: Annotated[int, Field(ge=1, le=200)] = 50,
            ctx: Context = None,
        ) -> dict:
            """Parse every PDF in a folder and return all transactions combined, with a per-file status list."""
            return await run(None, ctx, _parse_folder, folder_path, passwords, max_files)

        @server.tool(annotations=READ_ONLY)
        async def get_saved_transactions(
            months: Annotated[int, Field(ge=1, le=36)] = 6,
            bank: str | None = None,
            category: str | None = None,
            ctx: Context = None,
        ) -> dict:
            """Read transactions already stored by the StmtForge pipeline (`stmtforge run`) in this project's database. Set STMTFORGE_PROJECT_DIR if the server is not started from the project folder."""
            return await run(None, ctx, _saved_transactions, months, bank, category)
    else:
        @server.tool(annotations=READ_ONLY)
        async def parse_statement(
            pdf_base64: Annotated[str, Field(description="The statement PDF, base64-encoded (max 10 MB).")],
            passwords: Passwords = None,
            bank: Annotated[str | None, Field(description="Bank key if known (see list_supported_banks); auto-detected otherwise.")] = None,
            ctx: Context = None,
        ) -> dict:
            """Parse one credit card statement PDF into categorised transactions plus a spend summary. The PDF and passwords are processed in memory and deleted immediately; nothing is stored. Billed per successful parse."""
            data = _decode_pdf(pdf_base64)
            return await run(EVENT_PARSE, ctx, service.parse_statement_bytes, data, passwords, bank)

    # ── Analysis ─────────────────────────────────────────────────────────────

    @server.tool(annotations=READ_ONLY)
    async def summarize_spend(
        transactions: Annotated[list[dict[str, Any]], Field(description="Transactions as returned by parse_statement.")],
        months: Annotated[int | None, Field(ge=1, le=60, description="Months covered; inferred from dates if omitted.")] = None,
        ctx: Context = None,
    ) -> dict:
        """Totals by category, by month and top merchants for a list of transactions."""
        return await run(None, ctx, service.summarize_spend, transactions, months)

    @server.tool(annotations=READ_ONLY)
    async def recommend_cards(
        transactions: Transactions = None,
        monthly_category_spend: CategorySpend = None,
        max_annual_fee: Annotated[int | None, Field(ge=0, description="Only cards with annual fee ≤ this (INR).")] = None,
        free_only: bool = False,
        goal: Annotated[str | None, Field(description="Optional card tag filter: cashback, travel, lounge, miles, premium, fuel...")] = None,
        top_n: Annotated[int, Field(ge=1, le=20)] = 5,
        ctx: Context = None,
    ) -> dict:
        """Rank Indian credit cards by net annual value (rewards minus fees, with caps, fee waivers and milestones) for the user's actual spend."""
        return await run(EVENT_ANALYSIS, ctx, service.recommend_cards, transactions,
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
        ctx: Context = None,
    ) -> dict:
        """Find the best combination of N cards and which card to use for each spend category."""
        return await run(EVENT_ANALYSIS, ctx, service.optimize_portfolio, transactions,
                         monthly_category_spend, n_cards=n_cards,
                         max_annual_fee_per_card=max_annual_fee_per_card,
                         free_only=free_only, candidate_card_ids=candidate_card_ids)

    @server.tool(annotations=READ_ONLY)
    async def compare_cards(
        card_ids: Annotated[list[str], Field(min_length=1, max_length=6, description="Card ids from list_cards.")],
        transactions: Transactions = None,
        monthly_category_spend: CategorySpend = None,
        ctx: Context = None,
    ) -> dict:
        """Compare specific cards side by side on the user's spend, with a per-category reward breakdown."""
        return await run(EVENT_ANALYSIS, ctx, service.compare_cards, card_ids,
                         transactions, monthly_category_spend)

    @server.tool(annotations=READ_ONLY)
    async def best_card_for_purchase(
        description: Annotated[str, Field(description="Merchant or purchase, e.g. 'Swiggy order' or 'MakeMyTrip flight'.")],
        amount: Annotated[float | None, Field(ge=0, description="Purchase amount in INR.")] = None,
        category: Annotated[str | None, Field(description="Override the auto-detected category.")] = None,
        my_card_ids: Annotated[list[str] | None, Field(description="Cards the user holds (ids from list_cards).")] = None,
        ctx: Context = None,
    ) -> dict:
        """Which card to swipe for a purchase: the best of the user's own cards and the best in the market."""
        return await run(None, ctx, service.best_card_for_purchase, description, amount,
                         category, my_card_ids)

    # ── Catalogue ────────────────────────────────────────────────────────────

    @server.tool(annotations=READ_ONLY)
    async def list_supported_banks(ctx: Context = None) -> list[dict]:
        """Banks with a dedicated statement parser."""
        return await run(None, ctx, service.supported_banks)

    @server.tool(annotations=READ_ONLY)
    async def list_cards(
        issuer: str | None = None,
        max_annual_fee: Annotated[int | None, Field(ge=0)] = None,
        tag: str | None = None,
        ctx: Context = None,
    ) -> list[dict]:
        """List cards in the rules database (id, issuer, fees, tags, last_verified)."""
        return await run(None, ctx, service.list_cards, issuer, max_annual_fee, tag)

    @server.tool(annotations=READ_ONLY)
    async def get_card_rules(card_id: str, ctx: Context = None) -> dict:
        """Full reward rules for one card: earn rates per category, caps, merchant overrides, fee waiver and milestones."""
        return await run(None, ctx, service.get_card, card_id)

    if mode == "public":
        @server.tool(annotations=READ_ONLY)
        async def get_usage(ctx: Context = None) -> dict:
            """This API key's plan and how much of this month's quota is used."""
            try:
                return billing.usage(_headers(ctx))
            except BillingError as exc:
                raise _tool_error(exc) from exc

    # ── Prompt & resource ────────────────────────────────────────────────────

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

    @server.resource("stmtforge://pricing", mime_type="application/json",
                     description="Free vs hosted plans")
    def pricing() -> str:
        return json.dumps(pricing_info(), indent=2)

    return server


def pricing_info() -> dict:
    return {
        "local": {
            "price": "free and open source (MIT)",
            "install": "pip install 'stmtforge[mcp]' && stmtforge mcp",
            "limits": "none; runs on your machine and statements never leave it",
        },
        "cloud": {
            "url": os.getenv("STMTFORGE_PUBLIC_URL", "https://stmtforge.app"),
            "plans": "Free tier with monthly limits; Pro for heavier use. "
                     "Sign in with Google; works as a Claude connector and Android app.",
        },
        "free_in_every_plan": ["summarize_spend", "best_card_for_purchase",
                               "list_cards", "get_card_rules", "list_supported_banks"],
    }


# ── helpers ──────────────────────────────────────────────────────────────────

def _version() -> str:
    try:
        from importlib.metadata import version
        return version("stmtforge")
    except Exception:
        return "dev"


def _headers(ctx: Context | None):
    if ctx is None:
        return None
    try:
        return ctx.headers
    except Exception:
        return None


def _decode_pdf(pdf_base64: str) -> bytes:
    raw = pdf_base64.strip()
    if raw.startswith("data:"):
        raw = raw.split(",", 1)[-1]
    if len(raw) > service.MAX_PDF_BYTES * 4 // 3 + 16:
        raise ToolError("PDF is larger than the size limit.")
    try:
        return base64.b64decode(raw, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ToolError("pdf_base64 is not valid base64.") from exc


def _parse_folder(folder_path: str, passwords, max_files: int) -> dict:
    folder = Path(folder_path).expanduser()
    if not folder.is_dir():
        raise service.StmtForgeError(f"Folder not found: {folder}")
    pdfs = sorted(folder.rglob("*.pdf"))[:max_files]
    files, transactions = [], []
    for pdf in pdfs:
        try:
            res = service.parse_statement_file(pdf, passwords)
            files.append({"file": pdf.name, "bank": res["bank"],
                          "transactions": res["transaction_count"]})
            transactions.extend({**t, "bank": res["bank"]} for t in res["transactions"])
        except service.StmtForgeError as exc:
            files.append({"file": pdf.name, "error": str(exc)})
    # The same statement is often saved twice; drop exact duplicates.
    seen, unique = set(), []
    for t in transactions:
        key = (t["date"], t["description"], t["amount"], t["type"])
        if key not in seen:
            seen.add(key)
            unique.append(t)
    return {
        "files": files,
        "transaction_count": len(unique),
        "transactions": unique,
        "summary": service.summarize_spend(unique) if unique else None,
    }


def _saved_transactions(months: int, bank: str | None, category: str | None) -> dict:
    from datetime import date, timedelta

    try:
        from stmtforge.database.db import Database
        db = Database()
    except FileNotFoundError as exc:
        raise service.StmtForgeError(
            "No StmtForge project found. Run `stmtforge init` and `stmtforge run`, or "
            "set STMTFORGE_PROJECT_DIR to your project folder.") from exc
    filters: dict = {"date_from": (date.today() - timedelta(days=months * 31)).isoformat()}
    if bank:
        filters["bank"] = bank
    if category:
        filters["category"] = category
    df = db.get_transactions(filters=filters)
    cols = [c for c in ("date", "description", "amount", "type", "category", "bank",
                        "card_name") if c in df.columns]
    rows = df[cols].to_dict(orient="records") if not df.empty else []
    return {"transaction_count": len(rows), "transactions": rows,
            "summary": service.summarize_spend(rows, months) if rows else None}


# ── HTTP app (public / Apify) ────────────────────────────────────────────────

def build_public_http_app(billing: Billing, mcp_path: str = "/mcp"):
    """Stateless Streamable-HTTP app with no accounts, for platforms that do
    their own auth and billing (Apify Standby)."""
    from starlette.requests import Request
    from starlette.responses import JSONResponse

    server = build_server("public", billing)

    @server.custom_route("/health", methods=["GET"])
    async def health(request: Request):
        return JSONResponse({"status": "ok", "version": _version()})

    return server.streamable_http_app(
        streamable_http_path=mcp_path,
        stateless_http=True,
        json_response=True,
        host=os.getenv("STMTFORGE_HOST", "0.0.0.0"),
        max_request_body_size=service.MAX_PDF_BYTES * 2,
    )
