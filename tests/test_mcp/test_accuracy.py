"""Every supported bank, end to end on its synthetic statement, plus the totals check."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "fixtures"))
from make_statements import ALL_BANKS, BANK_CREDITS, BANK_SPEND, BANK_TXNS, make_bank_statement  # noqa: E402

from stmtforge.mcp import service  # noqa: E402
from stmtforge.suggestor.engine import compute_reward  # noqa: E402
from stmtforge.suggestor.spend_vector import SpendVector  # noqa: E402


@pytest.mark.parametrize("bank", ALL_BANKS)
def test_bank_matches_its_printed_totals(bank, tmp_path):
    r = service.parse_statement_file(make_bank_statement(tmp_path / "s.pdf", bank))
    assert r["bank"] == bank and r["parser"] == "deterministic"
    assert r["transaction_count"] == len(BANK_TXNS)   # both identical fares are kept
    assert r["summary"]["total_spend"] == pytest.approx(BANK_SPEND)
    assert r["summary"]["total_credits"] == pytest.approx(BANK_CREDITS)
    assert r["reconciliation"]["status"] == "matched" and not r["warnings"]


@pytest.mark.parametrize("bank", ALL_BANKS)
def test_missing_rows_are_reported(bank, tmp_path):
    r = service.parse_statement_file(make_bank_statement(tmp_path / "s.pdf", bank, drop=1))
    assert r["reconciliation"]["status"] == "mismatch"   # ₹645 of ₹23,642: under 3% off
    assert "probably missing" in r["warnings"][0]


def test_no_printed_total_is_not_a_pass(tmp_path):
    r = service.parse_statement_file(make_bank_statement(tmp_path / "s.pdf", "hdfc", totals=False))
    assert r["reconciliation"]["status"] == "unchecked"
    assert any("identical row was counted once" in w for w in r["warnings"])


def test_letterhead_beats_a_merchant_name(tmp_path, monkeypatch):
    import make_statements as m
    monkeypatch.setattr(m, "BANK_TXNS", [("03/10/2026", "JUPITER HOSPITAL PUNE", "645.00", "")])
    assert service.parse_statement_file(m.make_bank_statement(tmp_path / "s.pdf", "hdfc", totals=False))["bank"] == "hdfc"


def test_only_banks_seen_on_real_statements_lose_the_beta_label():
    beta = {b["bank"]: b["beta"] for b in service.supported_banks()}
    assert len(beta) == 9 and {b for b, v in beta.items() if not v} == set(service.TESTED_ON_REAL_STATEMENTS)


def test_recommendations_state_assumptions_and_rule_dates():
    r = service.recommend_cards(monthly_category_spend={"Shopping": 20000})
    assert r["assumptions"] and r["rules"]["oldest_check"] <= r["rules"]["newest_check"]
    assert all(x["last_verified"] and x["source_url"].startswith("https://") for x in r["recommendations"])


def _card(**extra):
    return {"id": "x", "name": "X", "issuer": "B", "annual_fee": 0,
            "categories": {"Others": {"earn_rate": 0.01, "raw": "1%"}}, **extra}


def _spend(cats, merchants=None):
    return SpendVector(period_months=1, date_from="", date_to="", transaction_count=1, categories=cats,
                       merchants=merchants or {}, total_monthly_avg=sum(cats.values()))


def test_merchant_spend_ceiling_is_applied():
    card = _card(categories={"Others": {"earn_rate": 0.01, "raw": "1%"}, "Groceries": {
        "earn_rate": 0.01, "raw": "1%", "merchant_overrides": {
            "instamart": {"earn_rate": 0.10, "raw": "10%", "cap_monthly_spend_inr": 2000}}}})
    r = compute_reward(card, _spend({"Groceries": 10000}, {"instamart": 10000}))
    assert r.gross_annual_reward == pytest.approx((2000 * 0.10 + 8000 * 0.01) * 12)
    assert any("Cap hit" in c for c in r.caveats)


def test_quarterly_milestone_pays_four_times_a_year():
    card = _card(milestones=[{"spend_threshold_inr": 30000, "period_months": 3, "bonus_value_inr": 500,
                              "description": "Quarterly"}])
    r = compute_reward(card, _spend({"Shopping": 10000}))
    assert r.gross_annual_reward == pytest.approx(10000 * 0.01 * 12 + 2000)


def test_brand_only_rate_is_called_out():
    card = _card(categories={"Others": {"earn_rate": 0.01, "raw": "1%"}, "Shopping": {
        "earn_rate": 0.05, "raw": "5% on Flipkart", "merchant_overrides": {
            "flipkart": {"earn_rate": 0.05, "raw": "5% on Flipkart"}}}})
    assert any("too high" in c for c in compute_reward(card, _spend({"Shopping": 10000})).caveats)
    only = compute_reward(card, _spend({"Shopping": 10000}, {"flipkart": 10000}))
    assert not any("too high" in c for c in only.caveats)
