"""End-to-end tests for the local MCP server (in-memory and real stdio)."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import anyio
import pytest

pytest.importorskip("mcp")
from mcp import Client, StdioServerParameters  # noqa: E402

from stmtforge.mcp.server import build_server  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "fixtures"))
from make_statements import make_pdf  # noqa: E402

EXPECTED_DEBITS = 23542.25


def _payload(result):
    assert not result.is_error, result.content
    if result.structured_content is not None:
        sc = result.structured_content
        return sc.get("result", sc) if isinstance(sc, dict) and set(sc) == {"result"} else sc
    return json.loads(result.content[0].text)


@pytest.fixture(scope="module")
def pdfs(tmp_path_factory):
    d = tmp_path_factory.mktemp("stmts")
    return {
        "hdfc": make_pdf(d / "hdfc.pdf", "hdfc"),
        "axis": make_pdf(d / "axis.pdf", "axis"),
        "locked": make_pdf(d / "locked.pdf", "hdfc", password="MADH0101"),
    }


def test_tools_listed():
    async def main():
        async with Client(build_server("local")) as c:
            names = {t.name for t in (await c.list_tools()).tools}
        assert {"parse_statement", "parse_statement_folder", "recommend_cards",
                "optimize_card_portfolio", "best_card_for_purchase", "list_cards",
                "compare_cards", "summarize_spend", "get_card_rules"} <= names
    anyio.run(main)


def test_parse_and_recommend_flow(pdfs):
    async def main():
        async with Client(build_server("local")) as c:
            parsed = _payload(await c.call_tool("parse_statement", {"pdf_path": str(pdfs["hdfc"])}))
            assert parsed["bank"] == "hdfc"
            assert parsed["transaction_count"] == 8
            assert parsed["summary"]["total_spend"] == pytest.approx(EXPECTED_DEBITS)
            cats = {t["description"]: t["category"] for t in parsed["transactions"]}
            assert cats["MAKEMYTRIP INDIA FLIGHT"] == "Travel"
            assert cats["NETFLIX COM"] == "Subscriptions"

            txns = parsed["transactions"]
            recs = _payload(await c.call_tool("recommend_cards", {"transactions": txns, "top_n": 3}))
            assert len(recs["recommendations"]) == 3
            values = [r["net_annual_value"] for r in recs["recommendations"]]
            assert values == sorted(values, reverse=True)

            port = _payload(await c.call_tool("optimize_card_portfolio",
                                              {"transactions": txns, "n_cards": 2}))
            assert port["n_cards"] == 2
            assert port["combined_net_annual_value"] >= values[0] - 1

            best = _payload(await c.call_tool("best_card_for_purchase",
                                              {"description": "Swiggy", "amount": 500}))
            assert best["category"] == "Food & Dining"
            assert best["best_in_market"]["estimated_reward_inr"] > 0
    anyio.run(main)


def test_locked_pdf_needs_password(pdfs):
    async def main():
        async with Client(build_server("local")) as c:
            bad = await c.call_tool("parse_statement", {"pdf_path": str(pdfs["locked"])})
            assert bad.is_error and "password" in bad.content[0].text.lower()
            ok = _payload(await c.call_tool("parse_statement", {
                "pdf_path": str(pdfs["locked"]), "passwords": ["wrong", "MADH0101"]}))
            assert ok["transaction_count"] == 8
    anyio.run(main)


def test_folder_dedupes(pdfs, tmp_path):
    for name in ("a.pdf", "b.pdf"):
        (tmp_path / name).write_bytes(pdfs["hdfc"].read_bytes())
    async def main():
        async with Client(build_server("local")) as c:
            res = _payload(await c.call_tool("parse_statement_folder", {"folder_path": str(tmp_path)}))
            assert len(res["files"]) == 2
            assert res["transaction_count"] == 8
    anyio.run(main)


def test_budget_input_and_errors():
    async def main():
        async with Client(build_server("local")) as c:
            recs = _payload(await c.call_tool("recommend_cards", {
                "monthly_category_spend": {"Food & Dining": 6000, "Shopping": 8000, "Fuel": 3000},
                "free_only": True, "top_n": 2}))
            assert all(r["annual_fee"] == 0 for r in recs["recommendations"])
            assert recs["spend_profile"]["excluded_monthly_spend"] == {"Fuel": 3000}
            err = await c.call_tool("get_card_rules", {"card_id": "nope"})
            assert err.is_error
            err = await c.call_tool("recommend_cards", {})
            assert err.is_error
    anyio.run(main)


def test_stdio_transport(pdfs):
    """Spawn `python -m stmtforge.mcp` exactly as Claude Desktop would."""
    params = StdioServerParameters(command=sys.executable, args=["-m", "stmtforge.mcp"],
                                   env={**os.environ})

    async def main():
        async with Client(params) as c:
            banks = _payload(await c.call_tool("list_supported_banks", {}))
            assert {b["bank"] for b in banks} >= {"hdfc", "icici", "sbi", "axis"}
            parsed = _payload(await c.call_tool("parse_statement", {"pdf_path": str(pdfs["axis"])}))
            assert parsed["bank"] == "axis" and parsed["transaction_count"] == 8
    anyio.run(main)
