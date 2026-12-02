"""Stateless StmtForge operations exposed by the MCP server.

Everything here is pure: no config.yaml, no SQLite, no Gmail. Inputs come in
as a PDF path or plain transaction dicts and results go out as JSON-ready
dicts. That is what lets the same code run on a user's laptop (free, local
MCP server) and on a hosted multi-tenant server (paid), where nothing about a
user's statement may be written to disk beyond a short-lived temp file.
"""

from __future__ import annotations

import math
import os
import re
import shutil
import tempfile
from collections import Counter, defaultdict
from dataclasses import asdict
from datetime import date
from functools import lru_cache
from pathlib import Path
from typing import Any, Iterable

import pandas as pd
import pikepdf

from stmtforge.mcp.categories import default_category_config
from stmtforge.parsers.categorizer import Categorizer
from stmtforge.parsers.generic_parser import GenericParser
from stmtforge.parsers.registry import get_parser, list_available_parsers
from stmtforge.suggestor.card_advisor import CardAdvisor
from stmtforge.suggestor.card_db import CardDB
from stmtforge.suggestor.engine import compute_reward
from stmtforge.suggestor.optimizer import best_n_card_combo, rank_cards
from stmtforge.suggestor.spend_vector import (
    REWARD_EXCLUDED_CATEGORIES,
    SpendVector,
    _extract_merchant,
)

MAX_PDF_BYTES = int(os.getenv("STMTFORGE_MAX_PDF_BYTES", str(10 * 1024 * 1024)))
# Uploads travel in an HTTP request body, which the host may cap well below the
# size this process can happily parse (Vercel: 4.5 MB). Statements fetched
# server-side from Gmail are not subject to that, so they use MAX_PDF_BYTES.
MAX_UPLOAD_PDF_BYTES = int(os.getenv("STMTFORGE_MAX_UPLOAD_PDF_BYTES", str(MAX_PDF_BYTES)))
# Statements are a few pages; a cap stops crafted many-page PDFs from pinning a CPU.
MAX_PDF_PAGES = int(os.getenv("STMTFORGE_MAX_PDF_PAGES", "60"))

BANK_DISPLAY_NAMES = {
    "hdfc": "HDFC Bank",
    "icici": "ICICI Bank",
    "sbi": "SBI Card",
    "axis": "Axis Bank",
    "kotak": "Kotak Mahindra Bank",
    "yes": "Yes Bank (incl. Kiwi)",
    "csb": "CSB Bank (incl. Jupiter Edge)",
    "federal": "Federal Bank (incl. Scapia)",
    "idfc_first": "IDFC FIRST Bank",
}



class StmtForgeError(ValueError):
    """A user-facing error (bad input, wrong password, unknown card...)."""


# ── Shared singletons ────────────────────────────────────────────────────────

@lru_cache(maxsize=1)
def _categorizer() -> Categorizer:
    return Categorizer(config=default_category_config())


@lru_cache(maxsize=1)
def card_db() -> CardDB:
    try:
        return CardDB()
    except FileNotFoundError as exc:
        raise StmtForgeError(
            "Card rules database not found. Run `stmtforge init` in your project "
            "folder, or set STMTFORGE_CARDS_DIR to a checkout of "
            "https://github.com/madhav921/stmtforge-cards-db (rules/cards)."
        ) from exc


# ── Statement parsing ────────────────────────────────────────────────────────

def detect_bank(pdf_path: Path) -> str | None:
    """Detect the issuing bank from the first page text."""
    import pdfplumber

    try:
        with pdfplumber.open(str(pdf_path)) as pdf:
            if not pdf.pages:
                return None
            text = (pdf.pages[0].extract_text() or "").lower()
    except Exception:
        return None
    for bank, needles in _BANK_NEEDLES:
        if any(n in text for n in needles):
            return bank
    return None


_BANK_NEEDLES = [
        ("csb", ("csb bank", "edge csb", "jupiter")),
        ("federal", ("federal bank", "federalbank", "scapia")),
        ("idfc_first", ("idfc first", "idfcfirstbank")),
        ("axis", ("axis bank", "axisbank")),
        ("hdfc", ("hdfc bank", "hdfcbank")),
        ("sbi", ("sbi card", "sbicard")),
        ("icici", ("icici",)),
        ("yes", ("yes bank", "yesbank", "kiwi")),
        ("kotak", ("kotak mahindra", "kotak bank", "kotak credit card")),
]


def _full_text(pdf_path: Path) -> str:
    import pdfplumber
    try:
        with pdfplumber.open(str(pdf_path)) as pdf:
            return "\n".join((p.extract_text() or "") for p in pdf.pages[:MAX_PDF_PAGES])
    except Exception:
        return ""


def _detect_bank_from_text(text: str) -> str | None:
    """Last resort when page 1 is a cover sheet: scan the whole document."""
    low = (text or "").lower()
    for bank, needles in _BANK_NEEDLES:
        if any(n in low for n in needles):
            return bank
    return None


def _unlock(src: Path, dst: Path, passwords: Iterable[str]) -> bool:
    """Write a decrypted copy of ``src`` to ``dst``. Returns False if no password worked."""
    tried = [""] + [p for p in passwords if p]
    for pw in tried:
        try:
            with pikepdf.open(str(src), password=pw) as pdf:
                if len(pdf.pages) > MAX_PDF_PAGES:
                    raise StmtForgeError(
                        f"PDF has {len(pdf.pages)} pages; statements over {MAX_PDF_PAGES} "
                        "pages are not supported.")
                pdf.save(str(dst))
            return True
        except pikepdf.PasswordError:
            continue
        except pikepdf.PdfError as exc:
            raise StmtForgeError(f"Not a readable PDF: {exc}") from exc
    return False


_AMOUNT_RE = r"(?:rs\.?|inr|₹)?\s*([\d,]+\.\d{2}|[\d,]{3,})"

# Printed totals most Indian issuers put in the summary box. Used only to judge
# whether a parse looks complete — never as transaction data.
_TOTAL_PATTERNS = [
    ("purchases", re.compile(r"total\s+(?:spends?|purchases?)[^\d₹]{0,40}" + _AMOUNT_RE, re.I)),
    ("purchases", re.compile(r"(?:purchases?|debits?)\s*(?:&|and)\s*(?:other\s*)?(?:charges|debits)[^\d₹]{0,40}" + _AMOUNT_RE, re.I)),
    ("purchases", re.compile(r"total\s+debits?[^\d₹]{0,40}" + _AMOUNT_RE, re.I)),
    ("due", re.compile(r"total\s+amount\s+due[^\d₹]{0,40}" + _AMOUNT_RE, re.I)),
]


def statement_totals(text: str) -> dict:
    """Totals printed in the statement's summary box, if we can find them."""
    out: dict = {}
    for key, pattern in _TOTAL_PATTERNS:
        if key in out:
            continue
        m = pattern.search(text or "")
        if m:
            try:
                value = float(m.group(1).replace(",", ""))
            except ValueError:
                continue
            if value > 0:
                out[key] = round(value, 2)
    return out


def _coverage(transactions: list[dict], totals: dict) -> dict | None:
    """How much of the statement's own declared spend the parse accounts for."""
    declared = totals.get("purchases")
    if not declared:
        return None
    parsed = round(sum(t["amount"] for t in transactions if t["type"] == "debit"), 2)
    return {"declared_spend": declared, "parsed_spend": parsed,
            "ratio": round(parsed / declared, 3) if declared else None}


def _clean_records(df: pd.DataFrame) -> list[dict]:
    records = []
    categorizer = _categorizer()
    for row in df.to_dict(orient="records"):
        desc = str(row.get("description") or "").strip()
        rec = {
            "date": row.get("date"),
            "description": desc,
            "amount": round(float(row.get("amount") or 0), 2),
            "type": row.get("type") or "debit",
            "category": row.get("category") or categorizer.categorize(desc),
        }
        last4 = row.get("card_last4")
        if last4 and not (isinstance(last4, float) and math.isnan(last4)):
            rec["card_last4"] = str(last4)[-4:]
        records.append(rec)
    records.sort(key=lambda r: (r["date"] or "", r["description"]))
    return records


def parse_statement_file(
    pdf_path: str | Path,
    passwords: Iterable[str] | None = None,
    bank: str | None = None,
) -> dict:
    """Unlock, parse and categorise one credit card statement PDF.

    The decrypted copy lives in a private temp directory that is removed
    before this function returns.
    """
    src = Path(pdf_path).expanduser()
    if not src.is_file():
        raise StmtForgeError(f"File not found: {src}")
    if src.stat().st_size > MAX_PDF_BYTES:
        raise StmtForgeError(
            f"PDF is larger than the {MAX_PDF_BYTES // (1024 * 1024)} MB limit."
        )

    workdir = Path(tempfile.mkdtemp(prefix="stmtforge-"))
    try:
        unlocked = workdir / "statement.pdf"
        if not _unlock(src, unlocked, passwords or []):
            raise StmtForgeError(
                "The PDF is password-protected and none of the supplied passwords "
                "worked. Indian issuers usually use a mix of name, DOB (DDMM / "
                "DDMMYYYY) or the last digits of the card; pass candidates in "
                "`passwords`."
            )

        text = _full_text(unlocked)
        bank_key = ((bank or "").lower().strip() or detect_bank(unlocked)
                    or _detect_bank_from_text(text) or "unknown")
        totals = statement_totals(text)

        def run(name: str) -> list[dict]:
            try:
                parser = get_parser(bank_key) if name == "deterministic" else GenericParser()
                df = parser.parse(unlocked)
            except Exception:
                return []
            return _clean_records(df) if df is not None and not df.empty else []

        method = "deterministic" if bank_key in list_available_parsers() else "generic"
        transactions = run(method)
        cov = _coverage(transactions, totals)
        # The bank parser is trusted first, as locally. But a layout change can
        # leave it matching only a handful of rows, which used to pass silently;
        # when it misses most of the statement's own declared spend, the generic
        # parser gets a turn and whichever accounts for more of it wins.
        if method == "deterministic" and (not transactions or (cov and cov["ratio"] < 0.9)):
            alt = run("generic")
            alt_cov = _coverage(alt, totals)
            better = (not transactions
                      or (alt_cov and cov and alt_cov["ratio"] > cov["ratio"])
                      or (not cov and len(alt) > len(transactions)))
            if alt and better:
                transactions, cov, method = alt, alt_cov, "generic"

        warnings = []
        if not transactions:
            warnings.append(
                "No transactions found. The layout may be unsupported; the free "
                "local server can fall back to a local LLM via `stmtforge run`.")
        elif cov and cov["ratio"] < 0.9:
            warnings.append(
                f"Only {cov['parsed_spend']:,.0f} of the {cov['declared_spend']:,.0f} "
                "this statement says you spent could be read, so some transactions "
                "are probably missing.")
        return {
            "bank": bank_key,
            "bank_name": BANK_DISPLAY_NAMES.get(bank_key, "Unknown issuer"),
            "parser": method,
            "transaction_count": len(transactions),
            "transactions": transactions,
            "coverage": cov,
            "statement_totals": totals,
            "summary": summarize_spend(transactions) if transactions else None,
            "warnings": warnings,
        }
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def parse_statement_bytes(
    data: bytes,
    passwords: Iterable[str] | None = None,
    bank: str | None = None,
    trusted_source: bool = False,
) -> dict:
    """Same as :func:`parse_statement_file` for an in-memory PDF."""
    limit = MAX_PDF_BYTES if trusted_source else MAX_UPLOAD_PDF_BYTES
    if len(data) > limit:
        raise StmtForgeError(f"PDF is larger than the {limit // (1024 * 1024)} MB limit.")
    if not data.startswith(b"%PDF"):
        raise StmtForgeError("The uploaded data is not a PDF file.")
    fd, tmp = tempfile.mkstemp(prefix="stmtforge-", suffix=".pdf")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        return parse_statement_file(tmp, passwords=passwords, bank=bank)
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass


# ── Transactions → spend profile ────────────────────────────────────────────

def normalize_transactions(transactions: list[dict]) -> list[dict]:
    """Validate caller-supplied transactions and fill in missing categories."""
    if not isinstance(transactions, list):
        raise StmtForgeError("`transactions` must be a list of objects.")
    out = []
    categorizer = _categorizer()
    for i, t in enumerate(transactions):
        if not isinstance(t, dict):
            raise StmtForgeError(f"transactions[{i}] is not an object.")
        try:
            amount = abs(float(t.get("amount")))
        except (TypeError, ValueError):
            raise StmtForgeError(f"transactions[{i}].amount is not a number.")
        desc = str(t.get("description") or "")
        ttype = str(t.get("type") or "debit").lower()
        if ttype not in ("debit", "credit"):
            ttype = "debit"
        out.append({
            "date": str(t.get("date") or "")[:10] or None,
            "description": desc,
            "amount": amount,
            "type": ttype,
            "category": t.get("category") or categorizer.categorize(desc),
        })
    return out


def _months_covered(dates: list[str]) -> int:
    parsed = [pd.to_datetime(d, errors="coerce") for d in dates if d]
    parsed = [d for d in parsed if not pd.isna(d)]
    if not parsed:
        return 1
    span_days = (max(parsed) - min(parsed)).days + 1
    return max(1, round(span_days / 30.44))


def _merchant_key(description: str) -> str:
    known = _extract_merchant(description)
    if known:
        return known.title()
    words = re.sub(r"[^A-Za-z ]+", " ", description).split()
    return " ".join(words[:3]).title() or "Unknown"


def summarize_spend(transactions: list[dict], months: int | None = None) -> dict:
    """Totals by category, month and merchant for a list of transactions."""
    txns = normalize_transactions(transactions)
    debits = [t for t in txns if t["type"] == "debit"]
    credits = [t for t in txns if t["type"] == "credit"]
    months = months or _months_covered([t["date"] for t in txns])

    by_cat: dict[str, float] = defaultdict(float)
    by_month: dict[str, float] = defaultdict(float)
    by_merchant: dict[str, float] = defaultdict(float)
    for t in debits:
        by_cat[t["category"]] += t["amount"]
        if t["date"]:
            by_month[t["date"][:7]] += t["amount"]
        by_merchant[_merchant_key(t["description"])] += t["amount"]

    total = sum(t["amount"] for t in debits)
    dates = sorted(t["date"] for t in txns if t["date"])
    return {
        "period": {"from": dates[0] if dates else None,
                   "to": dates[-1] if dates else None,
                   "months": months},
        "total_spend": round(total, 2),
        "total_credits": round(sum(t["amount"] for t in credits), 2),
        "monthly_average_spend": round(total / months, 2),
        "debit_count": len(debits),
        "credit_count": len(credits),
        "by_category": [
            {"category": c, "total": round(v, 2), "monthly_average": round(v / months, 2),
             "share": round(v / total, 4) if total else 0.0}
            for c, v in sorted(by_cat.items(), key=lambda kv: -kv[1])
        ],
        "by_month": [{"month": m, "total": round(v, 2)} for m, v in sorted(by_month.items())],
        "top_merchants": [
            {"merchant": m, "total": round(v, 2)}
            for m, v in Counter(by_merchant).most_common(10)
        ],
    }


def build_spend_vector(
    transactions: list[dict] | None = None,
    monthly_category_spend: dict[str, float] | None = None,
    months: int | None = None,
) -> tuple[SpendVector, dict[str, float]]:
    """Build a SpendVector from transactions or a monthly per-category budget.

    Returns the vector and a dict of excluded (non-rewardable) monthly spend.
    """
    excluded: dict[str, float] = defaultdict(float)
    if transactions:
        txns = [t for t in normalize_transactions(transactions) if t["type"] == "debit"]
        if not txns:
            raise StmtForgeError("No debit transactions to analyse.")
        months = months or _months_covered([t["date"] for t in txns])
        cats: dict[str, float] = defaultdict(float)
        merchants: dict[str, float] = defaultdict(float)
        for t in txns:
            if t["category"] in REWARD_EXCLUDED_CATEGORIES:
                excluded[t["category"]] += t["amount"] / months
                continue
            cats[t["category"]] += t["amount"] / months
            m = _extract_merchant(t["description"])
            if m:
                merchants[m] += t["amount"] / months
        dates = sorted(t["date"] for t in txns if t["date"])
        sv = SpendVector(
            period_months=months,
            date_from=dates[0] if dates else "",
            date_to=dates[-1] if dates else "",
            transaction_count=len(txns),
            categories=dict(cats),
            merchants=dict(merchants),
            total_monthly_avg=sum(cats.values()),
        )
    elif monthly_category_spend:
        cats = {}
        for k, v in monthly_category_spend.items():
            try:
                val = float(v)
            except (TypeError, ValueError):
                raise StmtForgeError(f"Spend for '{k}' is not a number.")
            if val < 0:
                raise StmtForgeError(f"Spend for '{k}' is negative.")
            if k in REWARD_EXCLUDED_CATEGORIES:
                excluded[k] += val
            else:
                cats[k] = val
        today = date.today().isoformat()
        sv = SpendVector(
            period_months=1, date_from=today, date_to=today, transaction_count=0,
            categories=cats, merchants={}, total_monthly_avg=sum(cats.values()),
        )
    else:
        raise StmtForgeError(
            "Provide either `transactions` or `monthly_category_spend`."
        )
    if sv.total_monthly_avg <= 0:
        raise StmtForgeError("Rewardable spend is zero; nothing to optimise.")
    return sv, {k: round(v, 2) for k, v in excluded.items()}


# ── Card recommendations ────────────────────────────────────────────────────

def _card_brief(card: dict) -> dict:
    return {
        "card_id": card.get("id"),
        "name": card.get("name"),
        "issuer": card.get("issuer"),
        "network": card.get("network"),
        "annual_fee": card.get("annual_fee"),
        "joining_fee": card.get("joining_fee"),
        "reward_currency": card.get("reward_currency"),
        "tags": card.get("tags") or [],
        "last_verified": str(card.get("last_verified") or "") or None,
    }


def _reward_dict(result) -> dict:
    return {
        "card_id": result.card_id,
        "card_name": result.card_name,
        "issuer": result.issuer,
        "annual_fee": result.annual_fee,
        "effective_fee": round(result.effective_fee, 2),
        "fee_waived": result.fee_waived,
        "gross_annual_reward": round(result.gross_annual_reward, 2),
        "net_annual_value": round(result.net_annual_value, 2),
        "category_breakdown": [
            {
                "category": b.category,
                "monthly_spend": round(b.monthly_spend, 2),
                "earn_rate": b.earn_rate,
                "rule": b.raw_label,
                "annual_reward": round(b.annual_reward, 2),
                "capped": b.is_capped,
                **({"merchant": b.matched_merchant} if b.matched_merchant else {}),
            }
            for b in result.category_breakdowns if b.monthly_spend > 0
        ],
        "milestones": [asdict(m) for m in result.milestone_breakdowns],
        "caveats": list(result.caveats),
    }


def _disclaimer() -> str:
    return (
        "Estimates from public card rules in stmtforge-cards-db; issuers change "
        "terms often. Check `last_verified` and the issuer's site before applying. "
        "Not financial advice."
    )


def recommend_cards(
    transactions: list[dict] | None = None,
    monthly_category_spend: dict[str, float] | None = None,
    *,
    months: int | None = None,
    max_annual_fee: int | None = None,
    free_only: bool = False,
    goal: str | None = None,
    top_n: int = 5,
) -> dict:
    sv, excluded = build_spend_vector(transactions, monthly_category_spend, months)
    db = card_db()
    recs = rank_cards(sv, db, max_fee=max_annual_fee, goal=goal,
                      free_only=free_only, top_n=max(1, min(top_n, 20)))
    return {
        "spend_profile": {
            "monthly_rewardable_spend": round(sv.total_monthly_avg, 2),
            "by_category": {k: round(v, 2) for k, v in sorted(sv.categories.items(), key=lambda kv: -kv[1])},
            "excluded_monthly_spend": excluded,
            "months": sv.period_months,
        },
        "cards_evaluated": db.count(),
        "recommendations": [
            {"rank": r.rank, "why": r.why, **_reward_dict(r.result)} for r in recs
        ],
        "disclaimer": _disclaimer(),
    }


def optimize_portfolio(
    transactions: list[dict] | None = None,
    monthly_category_spend: dict[str, float] | None = None,
    *,
    n_cards: int = 2,
    months: int | None = None,
    max_annual_fee_per_card: int | None = None,
    free_only: bool = False,
    candidate_card_ids: list[str] | None = None,
) -> dict:
    sv, excluded = build_spend_vector(transactions, monthly_category_spend, months)
    n_cards = max(1, min(int(n_cards), 6))
    portfolio = best_n_card_combo(
        sv, card_db(), n=n_cards, max_fee_per_card=max_annual_fee_per_card,
        free_only=free_only, card_ids=candidate_card_ids or None,
    )
    if portfolio is None:
        raise StmtForgeError("No cards match those filters.")
    return {
        "n_cards": len(portfolio.cards),
        "combined_net_annual_value": round(portfolio.combined_net_annual_value, 2),
        "gain_vs_best_single_card": round(portfolio.vs_best_single, 2),
        "cards": [
            {"card_id": r.card_id, "card_name": r.card_name, "issuer": r.issuer,
             "annual_fee": r.annual_fee,
             "standalone_net_annual_value": round(r.net_annual_value, 2)}
            for r in portfolio.cards
        ],
        "use_card_for_category": portfolio.category_allocation,
        "rationale": portfolio.rationale,
        "excluded_monthly_spend": excluded,
        "disclaimer": _disclaimer(),
    }


def best_card_for_purchase(
    description: str,
    amount: float | None = None,
    category: str | None = None,
    my_card_ids: list[str] | None = None,
) -> dict:
    if not description and not category:
        raise StmtForgeError("Give a merchant/description or a category.")
    db = card_db()
    unknown = [c for c in (my_card_ids or []) if db.get_card(c) is None]
    if unknown:
        raise StmtForgeError(
            f"Unknown card ids: {', '.join(unknown)}. Use `list_cards` to find ids."
        )
    category = category or _categorizer().categorize(description or "")
    advice = CardAdvisor(db.all_cards(), my_card_ids or []).advise(category, description or "")

    def pick(card_id, name, rate):
        if not card_id:
            return None
        out = {"card_id": card_id, "card_name": name, "effective_reward_rate": round(rate, 4)}
        if amount:
            out["estimated_reward_inr"] = round(float(amount) * rate, 2)
        return out

    return {
        "category": category,
        "best_of_my_cards": pick(advice.best_user_card_id, advice.best_user_card_name,
                                 advice.best_user_earn_rate),
        "best_in_market": pick(advice.best_market_card_id, advice.best_market_card_name,
                               advice.best_market_earn_rate),
        "note": "Rates ignore monthly caps already used this cycle. " + _disclaimer(),
    }


def compare_cards(card_ids: list[str], transactions=None, monthly_category_spend=None,
                  months: int | None = None) -> dict:
    if not card_ids or len(card_ids) > 6:
        raise StmtForgeError("Pass between 1 and 6 card ids.")
    sv, excluded = build_spend_vector(transactions, monthly_category_spend, months)
    db = card_db()
    results = []
    for cid in card_ids:
        card = db.get_card(cid)
        if card is None:
            raise StmtForgeError(f"Unknown card id '{cid}'. Use `list_cards`.")
        results.append(_reward_dict(compute_reward(card, sv)))
    results.sort(key=lambda r: -r["net_annual_value"])
    return {"cards": results, "excluded_monthly_spend": excluded, "disclaimer": _disclaimer()}


# ── Catalogue ────────────────────────────────────────────────────────────────

def supported_banks() -> list[dict]:
    return [{"bank": b, "name": BANK_DISPLAY_NAMES.get(b, b)} for b in list_available_parsers()]


def list_cards(issuer: str | None = None, max_annual_fee: int | None = None,
               tag: str | None = None) -> list[dict]:
    cards = card_db().all_cards()
    if issuer:
        cards = [c for c in cards if issuer.lower() in str(c.get("issuer", "")).lower()]
    if max_annual_fee is not None:
        cards = [c for c in cards if (c.get("annual_fee") or 0) <= max_annual_fee]
    if tag:
        cards = [c for c in cards if tag.lower() in [t.lower() for t in (c.get("tags") or [])]]
    return [_card_brief(c) for c in sorted(cards, key=lambda c: c.get("id", ""))]


def get_card(card_id: str) -> dict[str, Any]:
    card = card_db().get_card(card_id)
    if card is None:
        raise StmtForgeError(f"Unknown card id '{card_id}'. Use `list_cards`.")
    return card


# ── Insights (parity with the local Streamlit dashboard) ────────────────────

def recurring_spend(transactions: list[dict], min_months: int = 3) -> list[dict]:
    """Merchants charged in at least ``min_months`` distinct months: the
    subscriptions and standing payments the local dashboard surfaces."""
    groups: dict[str, dict] = {}
    for t in transactions:
        if t.get("type") != "debit":
            continue
        key = (t.get("merchant") or _extract_merchant(t.get("description", "")) or "").strip()
        if not key:
            continue
        d = str(t.get("date") or "")
        g = groups.setdefault(key, {"merchant": key, "category": t.get("category"),
                                    "months": set(), "amounts": [], "last_date": ""})
        g["months"].add(d[:7])
        g["amounts"].append(float(t.get("amount") or 0))
        g["last_date"] = max(g["last_date"], d)
    out = []
    for g in groups.values():
        if len(g["months"]) < min_months:
            continue
        avg = sum(g["amounts"]) / len(g["amounts"])
        out.append({"merchant": g["merchant"], "category": g["category"],
                    "months_active": len(g["months"]), "average": round(avg, 2),
                    "estimated_annual": round(avg * 12, 2), "last_date": g["last_date"]})
    out.sort(key=lambda r: r["estimated_annual"], reverse=True)
    return out


def spend_insights(transactions: list[dict]) -> dict:
    """Month-on-month movement, the categories behind it, and recurring spend."""
    debits = [t for t in transactions if t.get("type") == "debit"]
    by_month: dict[str, float] = defaultdict(float)
    cat_month: dict[tuple, float] = defaultdict(float)
    for t in debits:
        m = str(t.get("date") or "")[:7]
        if not m:
            continue
        by_month[m] += float(t.get("amount") or 0)
        cat_month[(m, t.get("category") or "Other")] += float(t.get("amount") or 0)
    months = sorted(by_month)
    notes: list[dict] = []
    if len(months) >= 2:
        cur, prev = months[-1], months[-2]
        a, b = by_month[cur], by_month[prev]
        if b > 0:
            pct = (a - b) / b * 100
            notes.append({"kind": "month_on_month", "month": cur, "previous_month": prev,
                          "amount": round(a, 2), "previous_amount": round(b, 2),
                          "change_pct": round(pct, 1),
                          "text": f"{abs(pct):.0f}% {'more' if pct > 0 else 'less'} in {cur} "
                                  f"than {prev}: ₹{a:,.0f} against ₹{b:,.0f}"})
        moves = []
        cats = {c for (m, c) in cat_month if m in (cur, prev)}
        for c in cats:
            x, y = cat_month.get((cur, c), 0.0), cat_month.get((prev, c), 0.0)
            # Only movements worth reading about: a real rupee change, not a
            # category that happened to stay flat.
            if max(x, y) >= 500 and abs(x - y) >= max(200, 0.05 * max(x, y)):
                moves.append((x - y, c, x, y))
        moves.sort(key=lambda r: abs(r[0]), reverse=True)
        for delta, c, x, y in moves[:3]:
            notes.append({"kind": "category_move", "category": c, "change": round(delta, 2),
                          "amount": round(x, 2), "previous_amount": round(y, 2),
                          "text": f"{c}: ₹{abs(delta):,.0f} {'more' if delta > 0 else 'less'} "
                                  f"than last month"})
    if by_month:
        peak = max(by_month, key=lambda m: by_month[m])
        notes.append({"kind": "peak_month", "month": peak, "amount": round(by_month[peak], 2),
                      "text": f"Highest month so far: {peak} at ₹{by_month[peak]:,.0f}"})
    rec = recurring_spend(transactions)
    return {"notes": notes, "recurring": rec[:15],
            "recurring_annual_estimate": round(sum(r["estimated_annual"] for r in rec), 2),
            "months_covered": len(months)}
