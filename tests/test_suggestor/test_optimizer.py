"""Phase 2 tests — optimizer (portfolio ranking and two-card combo).

Uses synthetic CardDB and SpendVectors — no database required.
"""

from __future__ import annotations

import pytest
from pathlib import Path
from unittest.mock import MagicMock

from stmtforge.suggestor.card_db import CardDB
from stmtforge.suggestor.optimizer import best_two_card_combo, rank_cards
from stmtforge.suggestor.spend_vector import SpendVector


# ── Helpers ───────────────────────────────────────────────────────────────────

def _sv(**categories) -> SpendVector:
    total = sum(categories.values())
    return SpendVector(
        period_months=6,
        date_from="2025-01-01",
        date_to="2025-06-30",
        transaction_count=100,
        categories=dict(categories),
        merchants={},
        total_monthly_avg=total,
    )


def _make_card(card_id, annual_fee, **cat_rates) -> dict:
    """Build a minimal card dict for optimizer testing."""
    cats = {}
    for cat, rate in cat_rates.items():
        cat_name = cat.replace("__", " & ")
        caps = {}
        cats[cat_name] = {"earn_rate": rate, "raw": f"{rate*100:.0f}%", **caps}
    return {
        "id": card_id,
        "name": card_id.replace("_", " ").title(),
        "issuer": "Test Bank",
        "network": "Visa",
        "annual_fee": annual_fee,
        "joining_fee": 0,
        "reward_currency": "cashback",
        "reward_unit_value": 1.0,
        "categories": cats,
        "milestones": [],
        "last_verified": "2025-01-01",
        "tags": [],
    }


def _make_card_db(cards: list[dict]) -> CardDB:
    """Create a CardDB backed by in-memory card dicts (no filesystem needed)."""
    db = MagicMock(spec=CardDB)
    db.all_cards.return_value = cards
    db.count.return_value = len(cards)
    db.all_card_ids.return_value = [c["id"] for c in cards]
    db.get_card.side_effect = lambda cid: next(
        (c for c in cards if c["id"] == cid), None
    )

    def _cards_for_issuer(issuer):
        return [c for c in cards if c.get("issuer") == issuer]
    db.cards_for_issuer.side_effect = _cards_for_issuer

    def _filter_by_max_fee(max_fee):
        return [c for c in cards if c.get("annual_fee", 0) <= max_fee]
    db.filter_by_max_fee.side_effect = _filter_by_max_fee

    def _filter_free_only():
        return [c for c in cards if c.get("annual_fee", 0) == 0]
    db.filter_free_only.side_effect = _filter_free_only

    return db


# ── Ranking order ─────────────────────────────────────────────────────────────

class TestRankCards:
    def test_best_card_ranked_first(self):
        """Card with highest cashback rate should rank first."""
        cards = [
            _make_card("card_a", 0, Others=0.01),
            _make_card("card_b", 0, Others=0.05),  # best
            _make_card("card_c", 0, Others=0.02),
        ]
        db = _make_card_db(cards)
        sv = _sv(Others=10_000)
        recs = rank_cards(sv, db, top_n=3)
        assert recs[0].card_id == "card_b"

    def test_all_cards_ranked(self):
        cards = [_make_card(f"card_{i}", 0, Others=0.01 * (i + 1)) for i in range(5)]
        db = _make_card_db(cards)
        sv = _sv(Others=10_000)
        recs = rank_cards(sv, db, top_n=10)
        assert len(recs) == 5

    def test_rank_numbers_sequential(self):
        cards = [_make_card(f"card_{i}", 0, Others=0.01) for i in range(3)]
        db = _make_card_db(cards)
        sv = _sv(Others=5_000)
        recs = rank_cards(sv, db, top_n=3)
        assert [r.rank for r in recs] == [1, 2, 3]

    def test_top_n_limits_results(self):
        cards = [_make_card(f"card_{i}", 0, Others=0.01) for i in range(10)]
        db = _make_card_db(cards)
        sv = _sv(Others=5_000)
        recs = rank_cards(sv, db, top_n=3)
        assert len(recs) == 3

    def test_free_card_beats_paid_card_at_same_rate(self):
        cards = [
            _make_card("paid_card", 1000, Others=0.05),
            _make_card("free_card", 0, Others=0.05),
        ]
        db = _make_card_db(cards)
        sv = _sv(Others=5_000)  # ₹5k/month = ₹3k/year (less than ₹1000 fee shortfall at low spend)
        recs = rank_cards(sv, db, top_n=2)
        # Both earn ₹3,000/year; free card net=₹3,000, paid net=₹2,000
        assert recs[0].card_id == "free_card"

    def test_high_fee_card_can_win_on_high_spend(self):
        """A premium card with higher rate should beat a free card at high spend."""
        cards = [
            _make_card("premium_card", 5000, Others=0.10),  # 10% rate, ₹5k fee
            _make_card("free_card", 0, Others=0.01),         # 1% rate, no fee
        ]
        db = _make_card_db(cards)
        sv = _sv(Others=100_000)  # ₹100k/month
        recs = rank_cards(sv, db, top_n=2)
        # Premium: ₹100k × 10% × 12 − ₹5k = ₹115k net
        # Free:    ₹100k × 1%  × 12 − ₹0  = ₹12k net
        assert recs[0].card_id == "premium_card"


# ── max_fee filter ────────────────────────────────────────────────────────────

class TestMaxFeeFilter:
    def test_max_fee_excludes_expensive_cards(self):
        cards = [
            _make_card("cheap_card", 499, Others=0.03),
            _make_card("expensive_card", 5000, Others=0.05),  # better rate but excluded
        ]
        db = _make_card_db(cards)
        sv = _sv(Others=10_000)
        recs = rank_cards(sv, db, max_fee=500, top_n=5)
        ids = [r.card_id for r in recs]
        assert "expensive_card" not in ids
        assert "cheap_card" in ids

    def test_max_fee_zero_returns_only_free_cards(self):
        cards = [
            _make_card("free_a", 0, Others=0.01),
            _make_card("paid_b", 499, Others=0.05),
        ]
        db = _make_card_db(cards)
        sv = _sv(Others=5_000)
        recs = rank_cards(sv, db, max_fee=0, top_n=5)
        assert all(r.annual_fee == 0 for r in recs)


# ── free_only filter ──────────────────────────────────────────────────────────

class TestFreeOnlyFilter:
    def test_free_only_excludes_paid_cards(self):
        cards = [
            _make_card("free_a", 0, Others=0.01),
            _make_card("free_b", 0, Others=0.02),
            _make_card("paid_c", 500, Others=0.05),
        ]
        db = _make_card_db(cards)
        sv = _sv(Others=5_000)
        recs = rank_cards(sv, db, free_only=True, top_n=5)
        assert all(r.annual_fee == 0 for r in recs)
        assert len(recs) == 2


# ── Empty spend ───────────────────────────────────────────────────────────────

class TestEdgeCases:
    def test_empty_spend_all_cards_have_zero_gross(self):
        cards = [_make_card("c1", 0, Others=0.05)]
        db = _make_card_db(cards)
        sv = _sv(Others=0)
        recs = rank_cards(sv, db, top_n=5)
        assert all(r.result.gross_annual_reward == 0 for r in recs)

    def test_no_cards_after_filter_returns_empty(self):
        cards = [_make_card("expensive", 10_000, Others=0.05)]
        db = _make_card_db(cards)
        sv = _sv(Others=5_000)
        recs = rank_cards(sv, db, max_fee=0, top_n=5)
        assert recs == []

    def test_single_card_ranks_as_one(self):
        cards = [_make_card("solo", 0, Others=0.02)]
        db = _make_card_db(cards)
        sv = _sv(Others=5_000)
        recs = rank_cards(sv, db, top_n=5)
        assert len(recs) == 1
        assert recs[0].rank == 1


# ── Two-card combo ────────────────────────────────────────────────────────────

class TestTwoCardCombo:
    def test_combo_returned_for_two_complementary_cards(self):
        """Card A is best for shopping; Card B is best for food."""
        cards = [
            _make_card("shopping_card", 0, Shopping=0.10, Others=0.01),
            _make_card("food_card", 0, **{"Food__Dining": 0.10}, Others=0.01),
        ]
        db = _make_card_db(cards)
        sv = _sv(Shopping=10_000, **{"Food & Dining": 10_000})
        combo = best_two_card_combo(sv, db)
        assert combo is not None
        assert combo.combined_net_annual_value > 0

    def test_combo_combined_value_greater_than_best_single(self):
        """Combined portfolio should be worth more than either card alone."""
        cards = [
            _make_card("card_a", 0, Shopping=0.05, Others=0.01),
            _make_card("card_b", 0, **{"Food__Dining": 0.05}, Others=0.01),
        ]
        db = _make_card_db(cards)
        sv = _sv(Shopping=10_000, **{"Food & Dining": 10_000})
        combo = best_two_card_combo(sv, db)
        assert combo is not None
        assert combo.vs_best_single >= 0  # combo ≥ best single

    def test_combo_none_with_only_one_card(self):
        cards = [_make_card("solo", 0, Others=0.01)]
        db = _make_card_db(cards)
        sv = _sv(Others=5_000)
        combo = best_two_card_combo(sv, db)
        assert combo is None

    def test_combo_cards_are_different(self):
        cards = [_make_card(f"card_{i}", 0, Others=0.01 * (i + 1)) for i in range(5)]
        db = _make_card_db(cards)
        sv = _sv(Others=10_000)
        combo = best_two_card_combo(sv, db)
        assert combo is not None
        assert combo.card_a.card_id != combo.card_b.card_id
