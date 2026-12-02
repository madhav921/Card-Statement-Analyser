"""The hosted MCP server – what users add to Claude as a custom connector.

Every tool acts on the signed-in user's own account (OAuth 2.1 bearer token
→ user id). Statements uploaded on the website or Android app are visible
here, and vice versa.
"""

from __future__ import annotations

import json
from typing import Annotated, Any

from pydantic import Field

from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.settings import AuthSettings, ClientRegistrationOptions, RevocationOptions
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

from stmtforge.cloud.accounts import Accounts
from stmtforge.cloud.auth import SCOPE, StmtForgeOAuthProvider
from stmtforge.cloud.repo import Repo
from stmtforge.cloud.settings import Settings
from stmtforge.mcp import service
from stmtforge.mcp.billing import BillingError
from stmtforge.mcp.server import CategorySpend, Passwords, _decode_pdf, _version

INSTRUCTIONS = """\
StmtForge is the user's personal credit card spend tracker for Indian cards.
Their statements (uploaded at the StmtForge website/app or with
upload_statement) are already parsed and stored in their account.

Start with get_account to see what's there. Use spend_summary for where the
money goes, recommend_cards / optimize_card_portfolio for which cards to get,
best_card_for_purchase before a purchase (it knows the cards they hold), and
get_transactions for specifics. If the account has no statements, either ask
them to upload one in the app or ask for rough monthly spend per category and
pass monthly_category_spend. Amounts are INR. Card terms change: always tell
the user to verify on the issuer's site before applying. Not financial advice.
"""

RO = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)
WRITE = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False)
DESTRUCTIVE = ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=True, openWorldHint=False)
Months = Annotated[int, Field(ge=1, le=36, description="How many recent months of history to use.")]


def build_connector(repo: Repo, accounts: Accounts, settings: Settings, gmail=None) -> MCPServer:
    server = MCPServer(
        name="stmtforge",
        title="StmtForge – your credit card spend & card optimiser",
        instructions=INSTRUCTIONS,
        website_url=settings.base_url,
        version=_version(),
        auth_server_provider=StmtForgeOAuthProvider(repo, settings),
        auth=AuthSettings(
            issuer_url=settings.base_url,
            resource_server_url=f"{settings.base_url}/mcp",
            validate_token_resource=False,
            service_documentation_url=f"{settings.base_url}/connect",
            client_registration_options=ClientRegistrationOptions(
                enabled=True, valid_scopes=[SCOPE], default_scopes=[SCOPE]),
            revocation_options=RevocationOptions(enabled=True),
            required_scopes=[SCOPE],
        ),
    )

    async def user() -> dict:
        tok = get_access_token()
        u = await accounts._t(repo.get_user, tok.subject) if tok and tok.subject else None
        if u is None:
            raise ToolError("Not signed in. Reconnect StmtForge in your AI app.")
        return u

    async def call(coro):
        try:
            return json.loads(json.dumps(await coro, default=str))
        except (service.StmtForgeError, BillingError) as exc:
            raise ToolError(str(exc)) from exc

    @server.tool(annotations=RO)
    async def get_account() -> dict:
        """The user's plan, this month's usage, number of stored statements and the cards they hold."""
        return await call(accounts.account(await user()))

    @server.tool(annotations=WRITE)
    async def upload_statement(
        pdf_base64: Annotated[str, Field(description="Statement PDF, base64-encoded (max 10 MB).")],
        passwords: Passwords = None,
        bank: Annotated[str | None, Field(description="Bank key if known; auto-detected otherwise.")] = None,
    ) -> dict:
        """Parse a statement PDF and save its transactions to the user's account. The PDF and passwords are not stored. Re-uploading the same file is free."""
        data = _decode_pdf(pdf_base64)
        return await call(accounts.upload_statement(await user(), data, passwords, bank, "mcp"))

    if gmail is not None:
        @server.tool(annotations=WRITE)
        async def sync_gmail_statements(
            full: Annotated[bool, Field(description="Re-scan several years of mail instead of only new mail.")] = False,
            months: Annotated[int | None, Field(ge=1, le=120, description="How many months back to search.")] = None,
            recheck: Annotated[bool, Field(description="Look again at emails skipped or locked before.")] = False,
        ) -> dict:
            """Import new credit card statements from the user's connected Gmail (read-only) into their account. Runs in batches: call again while `remaining` > 0. Reports how many statement emails were found and why any were skipped. If Gmail is not connected, ask the user to connect it on the StmtForge website (Import tab)."""
            return await call(gmail.sync(await user(), full=full, months=months, recheck=recheck))

    @server.tool(annotations=RO)
    async def list_statements() -> list[dict]:
        """Statements in the user's account: bank, period, transaction count, total spend."""
        return await call(accounts.statements(await user()))

    @server.tool(annotations=RO)
    async def get_transactions(
        months: Months = 3,
        category: Annotated[str | None, Field(description="e.g. Food & Dining, Travel, Shopping")] = None,
        txn_type: Annotated[str | None, Field(pattern="^(debit|credit)$")] = None,
        limit: Annotated[int, Field(ge=1, le=500)] = 100,
    ) -> list[dict]:
        """The user's transactions, newest first."""
        return await call(accounts.transactions(await user(), months=months, category=category,
                                                txn_type=txn_type, limit=limit))

    @server.tool(annotations=RO)
    async def spend_insights(months: Months = 6) -> dict:
        """What changed in the user's spending: month-on-month movement, the categories behind it, and recurring subscriptions with an estimated annual cost."""
        return await call(accounts.insights(await user(), months))

    @server.tool(annotations=RO)
    async def spend_summary(months: Months = 6) -> dict:
        """Spend by category, by month and top merchants from the user's statements."""
        return await call(accounts.summary(await user(), months))

    @server.tool(annotations=RO)
    async def recommend_cards(
        months: Months = 6,
        monthly_category_spend: CategorySpend = None,
        max_annual_fee: Annotated[int | None, Field(ge=0)] = None,
        free_only: bool = False,
        goal: Annotated[str | None, Field(description="cashback, travel, lounge, miles, premium...")] = None,
        top_n: Annotated[int, Field(ge=1, le=20)] = 5,
    ) -> dict:
        """Rank credit cards by net annual value on the user's real spend (or a monthly budget if given)."""
        return await call(accounts.recommend(await user(), months=months, budget=monthly_category_spend,
                                             max_annual_fee=max_annual_fee, free_only=free_only,
                                             goal=goal, top_n=top_n))

    @server.tool(annotations=RO)
    async def optimize_card_portfolio(
        n_cards: Annotated[int, Field(ge=1, le=6)] = 2,
        months: Months = 6,
        monthly_category_spend: CategorySpend = None,
        only_my_cards: Annotated[bool, Field(description="Only combine cards the user already holds.")] = False,
        max_annual_fee_per_card: Annotated[int | None, Field(ge=0)] = None,
        free_only: bool = False,
    ) -> dict:
        """Best combination of N cards and which card to use for each category."""
        return await call(accounts.portfolio(await user(), months=months, budget=monthly_category_spend,
                                             only_my_cards=only_my_cards, n_cards=n_cards,
                                             max_annual_fee_per_card=max_annual_fee_per_card,
                                             free_only=free_only))

    @server.tool(annotations=RO)
    async def compare_cards(
        card_ids: Annotated[list[str], Field(min_length=1, max_length=6)],
        months: Months = 6,
        monthly_category_spend: CategorySpend = None,
    ) -> dict:
        """Compare specific cards on the user's spend with per-category breakdowns."""
        return await call(accounts.compare(await user(), card_ids, months=months,
                                           budget=monthly_category_spend))

    @server.tool(annotations=RO)
    async def best_card_for_purchase(
        description: Annotated[str, Field(description="Merchant or purchase, e.g. 'Swiggy order'.")],
        amount: Annotated[float | None, Field(ge=0)] = None,
        category: str | None = None,
    ) -> dict:
        """Which of the user's cards to use for a purchase, and the best card in the market."""
        return await call(accounts.best_card(await user(), description, amount, category))

    @server.tool(annotations=RO)
    async def get_my_cards() -> list[dict]:
        """Cards the user has said they hold."""
        return await call(accounts.my_cards(await user()))

    @server.tool(annotations=WRITE)
    async def set_my_cards(card_ids: Annotated[list[str], Field(max_length=20, description="Card ids from list_cards; replaces the saved list.")]) -> list[dict]:
        """Save which cards the user holds (used by best_card_for_purchase and only_my_cards)."""
        return await call(accounts.set_my_cards(await user(), card_ids))

    @server.tool(annotations=DESTRUCTIVE)
    async def delete_statement(statement_id: str) -> dict:
        """Permanently delete one statement and its transactions from the user's account."""
        ok = await call(accounts.delete_statement(await user(), statement_id))
        if not ok:
            raise ToolError("No such statement.")
        return {"deleted": statement_id}

    @server.tool(annotations=RO)
    async def list_cards(issuer: str | None = None,
                         max_annual_fee: Annotated[int | None, Field(ge=0)] = None,
                         tag: str | None = None) -> list[dict]:
        """Cards in the public rules database (id, issuer, fees, tags, last_verified)."""
        return await call(accounts._t(service.list_cards, issuer, max_annual_fee, tag))

    @server.tool(annotations=RO)
    async def get_card_rules(card_id: str) -> dict[str, Any]:
        """Full reward rules for one card: earn rates, caps, merchant overrides, fee waiver, milestones."""
        return await call(accounts._t(service.get_card, card_id))

    return server
