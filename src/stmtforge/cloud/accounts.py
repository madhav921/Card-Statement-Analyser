"""User-scoped operations shared by the REST API (web/Android) and the MCP connector."""

from __future__ import annotations

import time

import anyio

from stmtforge.cloud.ops import PARSE_SECONDS, Quotas
from stmtforge.cloud.repo import Repo
from stmtforge.mcp import service
from stmtforge.mcp.billing import EVENT_ANALYSIS, EVENT_PARSE


class Accounts:
    def __init__(self, repo: Repo, quotas: Quotas, parse_concurrency: int = 4):
        self.repo, self.quotas = repo, quotas
        # CPU-bound parsing is capped per process; scale out with more replicas.
        self._parse_slots = anyio.CapacityLimiter(parse_concurrency)

    async def _t(self, fn, *a, **kw):
        return await anyio.to_thread.run_sync(lambda: fn(*a, **kw))

    # ── statements ───────────────────────────────────────────────────────────

    async def upload_statement(self, user: dict, pdf: bytes, passwords: list[str] | None,
                               bank: str | None, source: str,
                               trusted_source: bool = False) -> dict:
        fp = self.repo.fingerprint(user["id"], pdf)
        existing = await self._t(self.repo.find_statement_by_fingerprint, user["id"], fp)
        if existing:  # re-uploading the same file is free and stores nothing new
            return {"statement": _stmt_public(existing), "duplicate": True,
                    "message": "This statement was already uploaded."}
        await self.quotas.check(user, EVENT_PARSE)
        start = time.perf_counter()
        parsed = await anyio.to_thread.run_sync(
            lambda: service.parse_statement_bytes(pdf, passwords, bank, trusted_source),
            limiter=self._parse_slots)
        PARSE_SECONDS.observe(time.perf_counter() - start)
        if not parsed["transactions"]:
            raise service.StmtForgeError(
                "No transactions found in this PDF. Supported banks: "
                + ", ".join(b["name"] for b in service.supported_banks()) + ".")
        stmt = await self._t(self.repo.save_statement, user["id"], parsed["bank"], fp,
                             parsed["transactions"], source)
        if not stmt["duplicate"]:  # a concurrent upload of the same file already paid
            await self.quotas.record(user, EVENT_PARSE)
        return {"statement": _stmt_public(stmt), "duplicate": stmt["duplicate"],
                "bank_name": parsed["bank_name"], "summary": parsed["summary"],
                "parser": parsed["parser"], "coverage": parsed.get("coverage"),
                "warnings": parsed.get("warnings") or []}

    async def statements(self, user: dict) -> list[dict]:
        return await self._t(self.repo.list_statements, user["id"])

    async def delete_statement(self, user: dict, statement_id: str) -> bool:
        return await self._t(self.repo.delete_statement, user["id"], statement_id)

    async def transactions(self, user: dict, **filters) -> list[dict]:
        return await self._t(self.repo.get_transactions, user["id"], **filters)

    # ── insights ─────────────────────────────────────────────────────────────

    async def _history(self, user: dict, months: int) -> list[dict]:
        txns = await self._t(self.repo.get_transactions, user["id"], months=months)
        if not txns:
            raise service.StmtForgeError(
                "No statements in your account yet. Upload one in the StmtForge app, or "
                "pass monthly_category_spend for a quick estimate.")
        return txns

    async def summary(self, user: dict, months: int = 6) -> dict:
        txns = await self._history(user, months)
        return await self._t(service.summarize_spend, txns)

    async def insights(self, user: dict, months: int = 6) -> dict:
        txns = await self._history(user, months)
        return await self._t(service.spend_insights, txns)

    async def recommend(self, user: dict, *, months: int = 6, budget: dict | None = None,
                        **opts) -> dict:
        await self.quotas.check(user, EVENT_ANALYSIS)
        txns = None if budget else await self._history(user, months)
        res = await self._t(service.recommend_cards, txns, budget, **opts)
        await self.quotas.record(user, EVENT_ANALYSIS)
        return res

    async def portfolio(self, user: dict, *, months: int = 6, budget: dict | None = None,
                        only_my_cards: bool = False, **opts) -> dict:
        await self.quotas.check(user, EVENT_ANALYSIS)
        txns = None if budget else await self._history(user, months)
        if only_my_cards:
            mine = await self._t(self.repo.get_user_cards, user["id"])
            if not mine:
                raise service.StmtForgeError("Add the cards you hold first (set_my_cards).")
            opts["candidate_card_ids"] = mine
        res = await self._t(service.optimize_portfolio, txns, budget, **opts)
        await self.quotas.record(user, EVENT_ANALYSIS)
        return res

    async def compare(self, user: dict, card_ids: list[str], *, months: int = 6,
                      budget: dict | None = None) -> dict:
        await self.quotas.check(user, EVENT_ANALYSIS)
        txns = None if budget else await self._history(user, months)
        res = await self._t(service.compare_cards, card_ids, txns, budget)
        await self.quotas.record(user, EVENT_ANALYSIS)
        return res

    async def best_card(self, user: dict, description: str, amount: float | None = None,
                        category: str | None = None) -> dict:
        mine = await self._t(self.repo.get_user_cards, user["id"])
        return await self._t(service.best_card_for_purchase, description, amount, category, mine)

    # ── cards held ───────────────────────────────────────────────────────────

    async def my_cards(self, user: dict) -> list[dict]:
        ids = await self._t(self.repo.get_user_cards, user["id"])
        db = service.card_db()
        return [service._card_brief(db.get_card(i)) for i in ids if db.get_card(i)]

    async def set_my_cards(self, user: dict, card_ids: list[str]) -> list[dict]:
        db = service.card_db()
        unknown = [c for c in card_ids if db.get_card(c) is None]
        if unknown:
            raise service.StmtForgeError(f"Unknown card ids: {', '.join(unknown)}")
        if len(card_ids) > 20:
            raise service.StmtForgeError("At most 20 cards.")
        await self._t(self.repo.set_user_cards, user["id"], card_ids)
        return await self.my_cards(user)

    async def account(self, user: dict) -> dict:
        stmts = await self.statements(user)
        return {"user": {"id": user["id"], "email": user["email"], "name": user["name"]},
                **await self.quotas.summary(user),
                "statements": len(stmts),
                "cards_held": [c["card_id"] for c in await self.my_cards(user)]}


def _stmt_public(s: dict) -> dict:
    return {k: (str(v) if k in ("period_start", "period_end") and v else v)
            for k, v in s.items() if k not in ("user_id", "file_fingerprint", "duplicate")}
