"""Phase 2 tests — reward computation engine (no database required).

All tests use synthetic card definitions and SpendVectors so they run
completely offline and deterministically.
"""

from __future__ import annotations

import pytest
from stmtforge.suggestor.engine import compute_reward
from stmtforge.suggestor.spend_vector import SpendVector


# ── Helpers / fixtures ────────────────────────────────────────────────────────

def _sv(**categories) -> SpendVector:
    """Build a minimal SpendVector from category→monthly_spend kwargs."""
    total = sum(categories.values())
    return SpendVector(
        period_months=6,
        date_from="2025-01-01",
        date_to="2025-06-30",
        transaction_count=len(categories) * 10,
        categories=dict(categories),
        merchants={},
        total_monthly_avg=total,
    )


def _sv_with_merchants(**kwargs):
    """SpendVector with both categories and merchants.

    Pass categories as kwarg prefixed with 'cat_' and merchants as 'mer_'.
    e.g. _sv_with_merchants(cat_Food__Dining=5000, mer_swiggy=2000)
    """
    categories = {k[4:].replace("__", " & "): v
                  for k, v in kwargs.items() if k.startswith("cat_")}
    merchants = {k[4:]: v for k, v in kwargs.items() if k.startswith("mer_")}
    total = sum(categories.values())
    return SpendVector(
        period_months=6,
        date_from="2025-01-01",
        date_to="2025-06-30",
        transaction_count=50,
        categories=categories,
        merchants=merchants,
        total_monthly_avg=total,
    )


def _cashback_card(
    card_id="test_card",
    annual_fee=0,
    **category_rates,
) -> dict:
    """Build a minimal cashback card definition dict.

    Pass categories as keyword args: Shopping=0.05, Others=0.01
    Fee waiver can be added via fee_waiver kwarg.
    """
    categories = {}
    for cat, rate in category_rates.items():
        cat_name = cat.replace("__", " & ")
        categories[cat_name] = {"earn_rate": rate, "raw": f"{rate*100:.0f}% cashback"}
    return {
        "id": card_id,
        "name": card_id.replace("_", " ").title(),
        "issuer": "Test Bank",
        "network": "Visa",
        "annual_fee": annual_fee,
        "joining_fee": 0,
        "reward_currency": "cashback",
        "reward_unit_value": 1.0,
        "categories": categories,
        "milestones": [],
    }


def _cashback_card_with_cap(
    card_id="capped_card",
    annual_fee=0,
    rate=0.05,
    cap_monthly=500,
    category="Shopping",
) -> dict:
    return {
        "id": card_id,
        "name": card_id.title(),
        "issuer": "Test Bank",
        "network": "Visa",
        "annual_fee": annual_fee,
        "joining_fee": 0,
        "reward_currency": "cashback",
        "reward_unit_value": 1.0,
        "categories": {
            category: {
                "earn_rate": rate,
                "raw": f"{rate*100:.0f}% cashback",
                "cap_monthly_inr": cap_monthly,
            },
            "Others": {"earn_rate": 0.01, "raw": "1% cashback"},
        },
        "milestones": [],
    }


# ── Simple cashback ───────────────────────────────────────────────────────────

class TestSimpleCashback:
    def test_flat_cashback_no_fee(self):
        card = _cashback_card(Others=0.01)
        sv = _sv(Others=10_000)
        result = compute_reward(card, sv)
        # ₹10,000/month × 1% × 12 months = ₹1,200
        assert result.net_annual_value == pytest.approx(1_200.0, abs=1)
        assert result.fee_waived is False
        assert result.annual_fee == 0

    def test_5pct_cashback(self):
        card = _cashback_card(Shopping=0.05, Others=0.01)
        sv = _sv(Shopping=20_000, Others=5_000)
        result = compute_reward(card, sv)
        # Shopping: ₹20k × 5% × 12 = ₹12,000
        # Others:   ₹5k  × 1% × 12 = ₹600
        assert result.gross_annual_reward == pytest.approx(12_600.0, abs=1)
        assert result.net_annual_value == pytest.approx(12_600.0, abs=1)

    def test_multi_category(self):
        card = _cashback_card(
            **{"Food__Dining": 0.05, "Groceries": 0.03, "Others": 0.01}
        )
        sv = _sv(**{"Food & Dining": 8_000, "Groceries": 6_000, "Others": 4_000})
        result = compute_reward(card, sv)
        expected = (8000 * 0.05 + 6000 * 0.03 + 4000 * 0.01) * 12
        assert result.gross_annual_reward == pytest.approx(expected, abs=1)

    def test_zero_spend_produces_zero_reward(self):
        card = _cashback_card(Others=0.01)
        sv = _sv(Others=0)
        result = compute_reward(card, sv)
        assert result.gross_annual_reward == pytest.approx(0.0)
        assert result.net_annual_value == pytest.approx(0.0)


# ── Cap enforcement ───────────────────────────────────────────────────────────

class TestCaps:
    def test_cap_limits_reward(self):
        card = _cashback_card_with_cap(rate=0.05, cap_monthly=500, category="Shopping")
        sv = _sv(Shopping=20_000)
        result = compute_reward(card, sv)
        # Uncapped would be ₹1,000/month; cap is ₹500/month → ₹6,000/year
        assert result.gross_annual_reward == pytest.approx(6_000.0, abs=1)

    def test_cap_caveat_present(self):
        card = _cashback_card_with_cap(rate=0.05, cap_monthly=500, category="Shopping")
        sv = _sv(Shopping=20_000)
        result = compute_reward(card, sv)
        assert any("cap" in c.lower() or "capped" in c.lower() for c in result.caveats)

    def test_no_cap_caveat_when_under_cap(self):
        card = _cashback_card_with_cap(rate=0.05, cap_monthly=5_000, category="Shopping")
        sv = _sv(Shopping=5_000)  # earns ₹250/month, well under ₹5k cap
        result = compute_reward(card, sv)
        assert not result.caveats

    def test_is_capped_flag_on_breakdown(self):
        card = _cashback_card_with_cap(rate=0.05, cap_monthly=100, category="Shopping")
        sv = _sv(Shopping=10_000)
        result = compute_reward(card, sv)
        shopping_cb = next(
            (cb for cb in result.category_breakdowns if cb.category == "Shopping"), None
        )
        assert shopping_cb is not None
        assert shopping_cb.is_capped is True


# ── Fee waiver ────────────────────────────────────────────────────────────────

class TestFeeWaiver:
    def _paid_card_with_waiver(self, fee=999, waiver_annual=200_000):
        return {
            "id": "paid_card",
            "name": "Paid Card",
            "issuer": "Test Bank",
            "network": "Visa",
            "annual_fee": fee,
            "joining_fee": 0,
            "reward_currency": "cashback",
            "reward_unit_value": 1.0,
            "categories": {
                "Others": {"earn_rate": 0.01, "raw": "1% cashback"},
            },
            "milestones": [],
            "fee_waiver": {"type": "spend_threshold", "annual_spend": waiver_annual},
        }

    def test_fee_waived_when_threshold_met(self):
        card = self._paid_card_with_waiver(fee=999, waiver_annual=120_000)
        sv = _sv(Others=12_000)  # ₹12k/month × 12 = ₹144k/year > ₹120k threshold
        result = compute_reward(card, sv)
        assert result.fee_waived is True
        assert result.effective_fee == pytest.approx(0.0)
        # Net = gross - 0
        assert result.net_annual_value == pytest.approx(result.gross_annual_reward)

    def test_fee_not_waived_below_threshold(self):
        card = self._paid_card_with_waiver(fee=999, waiver_annual=300_000)
        sv = _sv(Others=10_000)  # ₹10k/month = ₹120k/year < ₹300k threshold
        result = compute_reward(card, sv)
        assert result.fee_waived is False
        assert result.effective_fee == pytest.approx(999.0)
        # Net = gross - 999
        assert result.net_annual_value == pytest.approx(
            result.gross_annual_reward - 999.0, abs=1
        )

    def test_fee_not_waived_caveat_present(self):
        card = self._paid_card_with_waiver(fee=999, waiver_annual=300_000)
        sv = _sv(Others=5_000)
        result = compute_reward(card, sv)
        assert any("not waived" in c.lower() or "₹999" in c for c in result.caveats)

    def test_zero_fee_card_has_no_waiver_logic(self):
        card = _cashback_card(Others=0.01, annual_fee=0)
        sv = _sv(Others=5_000)
        result = compute_reward(card, sv)
        assert result.fee_waived is False
        assert result.effective_fee == 0.0


# ── Milestones ────────────────────────────────────────────────────────────────

class TestMilestones:
    def _card_with_milestone(self, bonus=1_500, threshold=150_000, period=12):
        return {
            "id": "milestone_card",
            "name": "Milestone Card",
            "issuer": "Test Bank",
            "network": "Visa",
            "annual_fee": 1_000,
            "joining_fee": 0,
            "reward_currency": "cashback",
            "reward_unit_value": 1.0,
            "categories": {
                "Others": {"earn_rate": 0.005, "raw": "0.5% cashback"},
            },
            "milestones": [
                {
                    "spend_threshold_inr": threshold,
                    "period_months": period,
                    "bonus_value_inr": bonus,
                    "description": "Annual milestone bonus",
                }
            ],
        }

    def test_milestone_bonus_added_when_achieved(self):
        card = self._card_with_milestone(bonus=1_500, threshold=100_000, period=12)
        sv = _sv(Others=10_000)  # ₹10k/month = ₹120k/year > ₹100k
        result = compute_reward(card, sv)
        assert any(ms.achieved for ms in result.milestone_breakdowns)
        bonus_total = sum(ms.bonus_value_inr for ms in result.milestone_breakdowns if ms.achieved)
        assert bonus_total == pytest.approx(1_500.0)

    def test_milestone_not_added_when_not_achieved(self):
        card = self._card_with_milestone(bonus=1_500, threshold=300_000, period=12)
        sv = _sv(Others=10_000)  # ₹120k/year < ₹300k threshold
        result = compute_reward(card, sv)
        assert not any(ms.achieved for ms in result.milestone_breakdowns)


# ── Merchant overrides ────────────────────────────────────────────────────────

class TestMerchantOverrides:
    def _card_with_swiggy_override(self):
        return {
            "id": "swiggy_card",
            "name": "Swiggy Card",
            "issuer": "Test Bank",
            "network": "Visa",
            "annual_fee": 500,
            "joining_fee": 0,
            "reward_currency": "cashback",
            "reward_unit_value": 1.0,
            "categories": {
                "Food & Dining": {
                    "earn_rate": 0.02,
                    "raw": "2% on food",
                    "merchant_overrides": {
                        "swiggy": {
                            "earn_rate": 0.10,
                            "raw": "10% on Swiggy",
                            "cap_monthly_inr": 1_500,
                        }
                    },
                },
                "Others": {"earn_rate": 0.01, "raw": "1%"},
            },
            "milestones": [],
        }

    def test_merchant_override_applied_only_to_merchant_portion(self):
        """Override rate applies to merchant spend; base rate to remainder."""
        card = self._card_with_swiggy_override()
        sv = _sv_with_merchants(
            **{"cat_Food__Dining": 5_000, "mer_swiggy": 3_000}
        )
        result = compute_reward(card, sv)
        food_cb = next(
            (cb for cb in result.category_breakdowns
             if cb.category == "Food & Dining"), None
        )
        assert food_cb is not None
        # Swiggy ₹3k × 10% = ₹300, remainder ₹2k × 2% = ₹40 → total ₹340/month
        assert food_cb.monthly_reward == pytest.approx(340.0, abs=1)
        assert food_cb.matched_merchant == "swiggy"
        # Blended effective rate = ₹340 / ₹5000
        assert food_cb.earn_rate == pytest.approx(340.0 / 5000.0, rel=1e-3)

    def test_override_rate_does_NOT_apply_to_whole_category(self):
        """Guard regression: override must NOT inflate reward to override_rate × whole category."""
        card = self._card_with_swiggy_override()
        sv = _sv_with_merchants(
            **{"cat_Food__Dining": 5_000, "mer_swiggy": 3_000}
        )
        result = compute_reward(card, sv)
        food_cb = next(
            (cb for cb in result.category_breakdowns
             if cb.category == "Food & Dining"), None
        )
        assert food_cb is not None
        # The old buggy behaviour would give 5000 × 10% = ₹500; correct is ₹340
        assert food_cb.monthly_reward < 450.0

    def test_base_rate_used_when_no_relevant_merchant_spend(self):
        card = self._card_with_swiggy_override()
        sv = _sv(**{"Food & Dining": 5_000})  # No merchant data
        result = compute_reward(card, sv)
        food_cb = next(
            (cb for cb in result.category_breakdowns
             if cb.category == "Food & Dining"), None
        )
        assert food_cb is not None
        assert food_cb.earn_rate == pytest.approx(0.02)
        assert food_cb.matched_merchant is None

    def test_merchant_cap_limits_override_portion(self):
        """The override's cap_monthly_inr limits only the override portion."""
        card = self._card_with_swiggy_override()
        # Swiggy ₹20k/month × 10% = ₹2k but cap is ₹1,500
        sv = _sv_with_merchants(
            **{"cat_Food__Dining": 22_000, "mer_swiggy": 20_000}
        )
        result = compute_reward(card, sv)
        food_cb = next(
            (cb for cb in result.category_breakdowns
             if cb.category == "Food & Dining"), None
        )
        assert food_cb is not None
        # Override capped at ₹1,500; remainder ₹2k × 2% = ₹40 → total ≤ ₹1,540
        assert food_cb.monthly_reward <= 1_540.0


# ── Category fallback to Others ───────────────────────────────────────────────

class TestOthersFallback:
    def test_spend_category_not_in_card_falls_to_others(self):
        card = _cashback_card(Others=0.005)
        # No "Travel" category defined in this card; should fall to Others
        sv = _sv(Travel=10_000, Others=5_000)
        result = compute_reward(card, sv)
        # Travel ₹10k + Others ₹5k, both at 0.5% = ₹75/month = ₹900/year
        assert result.gross_annual_reward == pytest.approx(900.0, abs=1)


# ── Excluded categories ───────────────────────────────────────────────────────

class TestExcludedCategories:
    def _card_with_excluded(self, excluded: list[str]):
        """Card with 2% on Others but the given categories excluded."""
        return {
            "id": "excl_card",
            "name": "Exclusion Card",
            "issuer": "Test Bank",
            "network": "Visa",
            "annual_fee": 0,
            "joining_fee": 0,
            "reward_currency": "cashback",
            "reward_unit_value": 1.0,
            "categories": {
                "Others": {"earn_rate": 0.02, "raw": "2% cashback"},
            },
            "excluded_categories": excluded,
            "milestones": [],
        }

    def test_excluded_category_earns_zero(self):
        card = self._card_with_excluded(["Payments & Transfers"])
        sv = _sv(**{"Payments & Transfers": 25_000, "Others": 5_000})
        result = compute_reward(card, sv)
        # Only Others ₹5k × 2% × 12 = ₹1,200; P&T earns nothing
        assert result.gross_annual_reward == pytest.approx(1_200.0, abs=1)

    def test_excluded_category_no_others_fallback(self):
        """Excluded categories must NOT fall back to Others rate."""
        card = self._card_with_excluded(["Payments & Transfers", "EMI & Loans"])
        sv = _sv(**{"Payments & Transfers": 25_000, "EMI & Loans": 15_000, "Others": 5_000})
        result = compute_reward(card, sv)
        # Excluded spend does NOT earn Others rate
        assert result.gross_annual_reward == pytest.approx(5_000 * 0.02 * 12, abs=1)
        # No breakdown entry for excluded categories
        excluded_cats = {cb.category for cb in result.category_breakdowns}
        assert "Payments & Transfers" not in excluded_cats
        assert "EMI & Loans" not in excluded_cats

    def test_non_excluded_categories_earn_normally(self):
        card = self._card_with_excluded(["Payments & Transfers"])
        sv = _sv(**{"Payments & Transfers": 10_000, "Shopping": 8_000, "Others": 3_000})
        # Card only defines Others → Shopping falls to Others rate
        result = compute_reward(card, sv)
        expected = (8_000 + 3_000) * 0.02 * 12
        assert result.gross_annual_reward == pytest.approx(expected, abs=1)

    def test_fee_waiver_excludes_excluded_spend(self):
        """Fee waiver check uses only eligible spend (excluding excluded_categories)."""
        card = {
            "id": "paid_excl",
            "name": "Paid Exclusion Card",
            "issuer": "Test Bank",
            "network": "Visa",
            "annual_fee": 999,
            "joining_fee": 0,
            "reward_currency": "cashback",
            "reward_unit_value": 1.0,
            "categories": {
                "Others": {"earn_rate": 0.01, "raw": "1%"},
            },
            "excluded_categories": ["Payments & Transfers"],
            "milestones": [],
            # Waiver threshold 100k
            "fee_waiver": {"type": "spend_threshold", "annual_spend": 100_000},
        }
        # Total monthly = ₹10k (P&T) + ₹4k (Others) = ₹14k → annual ₹168k
        # But eligible = only ₹4k/month = ₹48k/year < ₹100k threshold
        sv = _sv(**{"Payments & Transfers": 10_000, "Others": 4_000})
        result = compute_reward(card, sv)
        # Fee should NOT be waived — eligible spend is only ₹48k, not ₹168k
        assert result.fee_waived is False
        assert result.effective_fee == pytest.approx(999.0)

    def test_empty_excluded_categories_list_has_no_effect(self):
        card = self._card_with_excluded([])
        sv = _sv(**{"Payments & Transfers": 10_000, "Others": 5_000})
        result = compute_reward(card, sv)
        # With no exclusions, P&T falls to Others rate
        expected = (10_000 + 5_000) * 0.02 * 12
        assert result.gross_annual_reward == pytest.approx(expected, abs=1)
