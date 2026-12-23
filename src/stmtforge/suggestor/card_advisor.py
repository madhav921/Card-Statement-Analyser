"""Per-transaction card advice engine.

For each transaction, determines which card from a given set earns the highest
effective reward rate, taking into account category rates and merchant overrides.

Pure functions; nothing is stored.

Typical usage
-------------
    from stmtforge.suggestor.card_db import CardDB
    from stmtforge.suggestor.card_advisor import CardAdvisor

    card_db = CardDB()
    user_card_ids = ["sbi_cashback", "hdfc_swiggy", "idfc_first_select"]

    advisor = CardAdvisor(
        all_cards=card_db.all_cards(),
        user_card_ids=user_card_ids,
    )
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional


@dataclass(frozen=True, slots=True)
class TransactionAdvice:
    """Best-card advice for a single transaction."""

    best_user_card_id: Optional[str]
    """card_id of the highest-earning card from the user's portfolio, or None."""

    best_user_card_name: Optional[str]
    """Display name of that card (short form for UI)."""

    best_user_earn_rate: float
    """Effective earn rate (₹ per ₹ spent) from the user's best card."""

    best_market_card_id: Optional[str]
    """card_id of the highest-earning card across ALL market cards, or None."""

    best_market_card_name: Optional[str]
    """Display name of the market-best card (short form for UI)."""

    best_market_earn_rate: float
    """Effective earn rate from the market-best card."""


def _short_name(card: dict) -> str:
    """Return a compact display name (issuer + card name without issuer prefix)."""
    issuer = card.get("issuer", "")
    name = card.get("name", card.get("id", ""))
    # Strip leading issuer words to keep it short
    for prefix in (issuer, issuer.replace(" Bank", ""), issuer.replace(" Card", "")):
        stripped = name.removeprefix(prefix).strip(" -–:")
        if stripped and stripped != name:
            return stripped
    return name


def _effective_earn_rate(card: dict, category: str, description: str) -> float:
    """Return the effective earn rate (₹/₹) for one card on a given transaction.

    Checks merchant overrides first; falls back to category rate, then Others.
    Excluded categories (e.g. "EMI & Loans", "Payments & Transfers") return 0.

    Parameters
    ----------
    card:
        A card definition dict as loaded by CardDB.
    category:
        Transaction category (must match the card rule categories).
    description:
        Raw transaction description string; used for merchant-keyword matching.
    """
    excluded: list[str] = card.get("excluded_categories") or []
    if category in excluded:
        return 0.0

    categories: dict = card.get("categories") or {}
    cat_def: dict = categories.get(category) or categories.get("Others") or {}
    if not cat_def:
        return 0.0

    base_rate: float = float(cat_def.get("earn_rate", 0.0))
    overrides: dict = cat_def.get("merchant_overrides") or {}

    if not overrides:
        return base_rate

    # Pick the highest-rate override whose keyword appears in the description
    desc_lower = description.lower()
    best_override_rate = base_rate
    for merchant_key, override_def in overrides.items():
        if not isinstance(override_def, dict):
            continue
        if merchant_key.lower() in desc_lower:
            rate = float(override_def.get("earn_rate", 0.0))
            if rate > best_override_rate:
                best_override_rate = rate

    return best_override_rate


class CardAdvisor:
    """Provides per-transaction best-card advice for two scopes: user cards and market cards.

    Parameters
    ----------
    all_cards:
        Full list of card dicts from CardDB.all_cards().
    user_card_ids:
        List of card_id strings the user actually owns.
        May be empty (in which case user-scope columns will be None/0.0).
    """

    def __init__(
        self,
        all_cards: list[dict],
        user_card_ids: list[str],
    ) -> None:
        self._all_cards: list[dict] = [c for c in all_cards if isinstance(c, dict)]
        _uid_set = set(user_card_ids or [])
        self._user_cards: list[dict] = [
            c for c in self._all_cards if c.get("id") in _uid_set
        ]
        # Short-name cache: card_id → short display name
        self._short: dict[str, str] = {c["id"]: _short_name(c) for c in self._all_cards}

    # ── Public API ────────────────────────────────────────────────

    def advise(self, category: str, description: str) -> TransactionAdvice:
        """Return the best card from each scope for this transaction.

        Parameters
        ----------
        category:
            Transaction category string.
        description:
            Raw transaction description.
        """
        best_u_card: dict | None = None
        best_u_rate = 0.0
        for card in self._user_cards:
            rate = _effective_earn_rate(card, category, description)
            if rate > best_u_rate:
                best_u_rate = rate
                best_u_card = card

        best_m_card: dict | None = None
        best_m_rate = 0.0
        for card in self._all_cards:
            rate = _effective_earn_rate(card, category, description)
            if rate > best_m_rate:
                best_m_rate = rate
                best_m_card = card

        return TransactionAdvice(
            best_user_card_id=best_u_card["id"] if best_u_card else None,
            best_user_card_name=self._short.get(best_u_card["id"]) if best_u_card else None,
            best_user_earn_rate=best_u_rate,
            best_market_card_id=best_m_card["id"] if best_m_card else None,
            best_market_card_name=self._short.get(best_m_card["id"]) if best_m_card else None,
            best_market_earn_rate=best_m_rate,
        )

    def user_card_count(self) -> int:
        return len(self._user_cards)

    @property
    def market_card_count(self) -> int:
        return len(self._all_cards)
