"""Average monthly spend per category and merchant."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Optional


# ── Merchant keyword map ──────────────────────────────────────────────────────
# Description keyword (lowercase, partial match) → canonical merchant name.
# These are used to populate SpendVector.merchants for merchant-specific
# card benefit matching in the reward engine.
_MERCHANT_KEYWORDS: list[tuple[str, str]] = [
    # Food delivery
    ("swiggy", "swiggy"),
    ("zomato", "zomato"),
    ("instamart", "instamart"),
    # Grocery
    ("blinkit", "blinkit"),
    ("bigbasket", "bigbasket"),
    ("grofers", "grofers"),
    ("zepto", "zepto"),
    ("jiomart", "jiomart"),
    # Shopping
    ("amazon", "amazon"),
    ("flipkart", "flipkart"),
    ("myntra", "myntra"),
    ("ajio", "ajio"),
    ("nykaa", "nykaa"),
    ("tata cliq", "tata"),
    ("tatacliq", "tata"),
    ("croma", "croma"),
    # Transport / ride
    ("uber", "uber"),
    ("ola cab", "ola"),
    ("rapido", "rapido"),
    # Fuel
    ("bpcl", "bpcl"),
    ("petrol", "petrol"),
    ("fuel", "fuel"),
    # Travel
    ("irctc", "irctc"),
    ("air india", "air india"),
    ("indigo", "indigo"),
    ("makemytrip", "makemytrip"),
    ("cleartrip", "cleartrip"),
    ("oyo", "oyo"),
    # Health
    ("1mg", "1mg"),
    ("pharmeasy", "pharmeasy"),
    ("apollo", "apollo"),
    # Entertainment
    ("bookmyshow", "bookmyshow"),
    ("pvr", "pvr"),
    ("inox", "inox"),
    ("netflix", "netflix"),
    ("hotstar", "hotstar"),
    ("spotify", "spotify"),
    # Utilities
    ("airtel", "airtel"),
    ("jio", "jio"),
    ("bsnl", "bsnl"),
    ("vodafone", "vodafone"),
    ("tata power", "tata power"),
    ("adani", "adani"),
    ("electricity", "electricity"),
    # Payments
    ("paytm", "paytm"),
    ("phonepe", "phonepe"),
    ("googlepay", "googlepay"),
    ("cred", "cred"),
]

# Pre-compiled patterns for performance (avoid recompiling per transaction)
_COMPILED_MERCHANTS: list[tuple[re.Pattern, str]] = [
    (re.compile(re.escape(kw), re.IGNORECASE), merchant)
    for kw, merchant in _MERCHANT_KEYWORDS
]


# Spend no card in the rules DB rewards. Left in, it falls through to each
# card's "Others" rate and overstates value (fuel, EMIs/fees, rent, payments).
REWARD_EXCLUDED_CATEGORIES = frozenset({"Payments & Transfers", "EMI & Fees", "Fuel", "Rent"})


@dataclass
class SpendVector:
    """Per-category monthly average spend derived from real parsed transactions.

    All monetary values are in ₹ (Indian Rupees).

    Attributes
    ----------
    period_months : int
        Number of months of data analyzed.
    date_from : str
        Start date of the analysis window (YYYY-MM-DD).
    date_to : str
        End date of the analysis window (YYYY-MM-DD).
    transaction_count : int
        Total number of debit transactions analyzed.
    categories : dict[str, float]
        Category name → monthly average spend in ₹.
        Includes all categories that had at least one transaction.
    merchants : dict[str, float]
        Canonical merchant name → monthly average spend in ₹.
        Only populated for known merchants defined in _MERCHANT_KEYWORDS.
    total_monthly_avg : float
        Total average monthly debit spend across all categories.
    """

    period_months: int
    date_from: str
    date_to: str
    transaction_count: int
    categories: dict[str, float] = field(default_factory=dict)
    merchants: dict[str, float] = field(default_factory=dict)
    total_monthly_avg: float = 0.0

    def category_spend(self, category: str) -> float:
        """Return monthly average spend for a category (0.0 if not present)."""
        return self.categories.get(category, 0.0)

    def merchant_spend(self, merchant_keyword: str) -> float:
        """Return monthly average spend matching a merchant keyword (case-insensitive).

        The keyword is matched against keys in ``self.merchants``.
        Returns 0.0 if no match.
        """
        kw_lower = merchant_keyword.lower()
        for merchant_name, amount in self.merchants.items():
            if kw_lower in merchant_name.lower():
                return amount
        return 0.0

    def as_dict(self) -> dict:
        """Serialise to a plain dict (for JSON export / dashboard display)."""
        return {
            "period_months": self.period_months,
            "date_from": self.date_from,
            "date_to": self.date_to,
            "transaction_count": self.transaction_count,
            "total_monthly_avg": round(self.total_monthly_avg, 2),
            "categories": {k: round(v, 2) for k, v in self.categories.items()},
            "merchants": {k: round(v, 2) for k, v in self.merchants.items()},
        }


def _extract_merchant(description: str) -> Optional[str]:
    """Return the first matching canonical merchant name, or None."""
    for pattern, merchant in _COMPILED_MERCHANTS:
        if pattern.search(description):
            return merchant
    return None
