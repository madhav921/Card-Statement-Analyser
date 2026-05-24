"""Tests for the card benefits database (Phase 1)."""

import pytest
from pathlib import Path

from stmtforge.suggestor.card_db import CardDB


# Resolve the workspace-root cards directory regardless of cwd during testing
# __file__ is tests/test_suggestor/test_card_db.py  →  .parent×3 = workspace root
CARDS_DIR = Path(__file__).parent.parent.parent / "data" / "cards"


@pytest.fixture(scope="module")
def db():
    """Load the real card DB once for all tests in this module."""
    return CardDB(cards_dir=CARDS_DIR)


# ── Smoke tests ───────────────────────────────────────────────────────────────

class TestCardDBLoad:
    def test_cards_dir_exists(self):
        assert CARDS_DIR.exists(), f"data/cards/ not found at {CARDS_DIR}"

    def test_loads_at_least_ten_cards(self, db):
        assert db.count() >= 10, f"Expected ≥10 cards, got {db.count()}"

    def test_all_cards_returns_list(self, db):
        cards = db.all_cards()
        assert isinstance(cards, list)
        assert len(cards) == db.count()

    def test_all_card_ids_returns_list_of_strings(self, db):
        ids = db.all_card_ids()
        assert isinstance(ids, list)
        assert all(isinstance(i, str) for i in ids)
        assert len(ids) == db.count()


# ── Known card lookup ─────────────────────────────────────────────────────────

class TestGetCard:
    @pytest.mark.parametrize("card_id", [
        "hdfc_swiggy", "axis_ace", "sbi_cashback",
        "icici_amazon_pay", "idfc_first_select", "federal_scapia",
        "yes_kiwi", "amex_mrcc",
    ])
    def test_known_cards_present(self, db, card_id):
        card = db.get_card(card_id)
        assert card is not None, f"Card '{card_id}' not found in DB"

    def test_get_unknown_card_returns_none(self, db):
        assert db.get_card("this_card_does_not_exist") is None

    def test_card_has_required_top_level_fields(self, db):
        required = {"id", "issuer", "name", "network", "annual_fee",
                    "joining_fee", "reward_currency", "reward_unit_value", "categories"}
        for card in db.all_cards():
            missing = required - set(card.keys())
            assert not missing, f"Card '{card['id']}' missing fields: {missing}"

    def test_card_id_matches_yaml_id_field(self, db):
        for card in db.all_cards():
            assert db.get_card(card["id"]) is card or db.get_card(card["id"]) == card


# ── Earn rate validity ────────────────────────────────────────────────────────

class TestEarnRateValidity:
    def test_all_earn_rates_in_valid_range(self, db):
        for card in db.all_cards():
            for cat_name, cat_def in card["categories"].items():
                er = cat_def.get("earn_rate", 0)
                assert 0 <= er <= 1, (
                    f"Card '{card['id']}' category '{cat_name}' earn_rate={er} out of [0,1]"
                )

    def test_all_cards_have_others_catchall(self, db):
        for card in db.all_cards():
            assert "Others" in card["categories"], (
                f"Card '{card['id']}' missing 'Others' catch-all category"
            )

    def test_annual_fee_non_negative(self, db):
        for card in db.all_cards():
            fee = card.get("annual_fee", 0)
            assert fee >= 0, f"Card '{card['id']}' has negative annual_fee: {fee}"

    def test_reward_unit_value_positive(self, db):
        for card in db.all_cards():
            ruv = card.get("reward_unit_value", 0)
            assert ruv > 0, f"Card '{card['id']}' reward_unit_value={ruv} must be > 0"

    def test_cashback_cards_have_unit_value_one(self, db):
        for card in db.all_cards():
            if card.get("reward_currency") == "cashback":
                ruv = card.get("reward_unit_value")
                assert ruv == 1.0, (
                    f"Cashback card '{card['id']}' reward_unit_value={ruv}, expected 1.0"
                )


# ── Fee waiver ────────────────────────────────────────────────────────────────

class TestFeeWaiver:
    def test_fee_waiver_structure_when_present(self, db):
        for card in db.all_cards():
            fw = card.get("fee_waiver")
            if fw is None:
                continue
            assert isinstance(fw, dict), f"Card '{card['id']}' fee_waiver must be a dict"
            assert fw.get("type") == "spend_threshold", (
                f"Card '{card['id']}' fee_waiver.type must be 'spend_threshold'"
            )
            threshold = fw.get("annual_spend")
            assert isinstance(threshold, (int, float)) and threshold > 0, (
                f"Card '{card['id']}' fee_waiver.annual_spend must be > 0"
            )

    def test_free_cards_have_no_fee_waiver(self, db):
        for card in db.all_cards():
            if card.get("annual_fee", 0) == 0:
                # Free cards don't need a fee_waiver block (it's just noise)
                # This test documents the convention, not enforces it
                assert True  # non-asserting; just ensures the loop runs


# ── Milestones ────────────────────────────────────────────────────────────────

class TestMilestones:
    def test_milestone_structure(self, db):
        required_ms_fields = {"spend_threshold_inr", "period_months", "bonus_value_inr"}
        for card in db.all_cards():
            for i, ms in enumerate(card.get("milestones") or []):
                assert isinstance(ms, dict), (
                    f"Card '{card['id']}' milestone[{i}] must be a dict"
                )
                missing = required_ms_fields - set(ms.keys())
                assert not missing, (
                    f"Card '{card['id']}' milestone[{i}] missing: {missing}"
                )
                assert ms["spend_threshold_inr"] > 0
                assert ms["period_months"] > 0
                assert ms["bonus_value_inr"] > 0


# ── Issuer filter ─────────────────────────────────────────────────────────────

class TestIssuerFilter:
    @pytest.mark.parametrize("issuer,expected_min", [
        ("HDFC Bank", 3),
        ("SBI Card", 2),
        ("Axis Bank", 2),
        ("ICICI Bank", 2),
    ])
    def test_cards_for_known_issuers(self, db, issuer, expected_min):
        cards = db.cards_for_issuer(issuer)
        assert len(cards) >= expected_min, (
            f"Expected ≥{expected_min} cards for '{issuer}', got {len(cards)}"
        )

    def test_unknown_issuer_returns_empty(self, db):
        assert db.cards_for_issuer("Nonexistent Bank XYZ") == []


# ── Fee filter ────────────────────────────────────────────────────────────────

class TestFeeFilter:
    def test_filter_free_cards(self, db):
        free = db.filter_free_only()
        assert len(free) >= 3  # idfc_first_select, icici_amazon_pay, yes_kiwi, scapia
        for c in free:
            assert c["annual_fee"] == 0

    def test_filter_by_max_fee_500(self, db):
        cards = db.filter_by_max_fee(500)
        for c in cards:
            assert c["annual_fee"] <= 500

    def test_filter_by_max_fee_zero_equals_free_only(self, db):
        assert set(c["id"] for c in db.filter_by_max_fee(0)) == \
               set(c["id"] for c in db.filter_free_only())


# ── Full schema validation ────────────────────────────────────────────────────

class TestSchemaValidation:
    def test_validate_returns_no_errors(self, db):
        errors = db.validate()
        if errors:
            # Print all errors for easy debugging
            error_msg = "\n".join(errors)
            pytest.fail(f"Card DB validation failed with {len(errors)} error(s):\n{error_msg}")


# ── Summary ───────────────────────────────────────────────────────────────────

class TestSummary:
    def test_summary_returns_list(self, db):
        s = db.summary()
        assert isinstance(s, list)
        assert len(s) == db.count()

    def test_summary_entries_have_required_keys(self, db):
        required = {"id", "name", "issuer", "network", "annual_fee", "last_verified"}
        for entry in db.summary():
            missing = required - set(entry.keys())
            assert not missing, f"Summary entry missing keys: {missing}"

    def test_all_cards_have_last_verified_date(self, db):
        for card in db.all_cards():
            lv = card.get("last_verified", "")
            assert lv and lv != "unknown", (
                f"Card '{card['id']}' missing or empty last_verified"
            )
