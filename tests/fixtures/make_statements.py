"""Generate synthetic credit card statement PDFs for tests.

These are NOT real statements. They mimic the text layout each bank parser
expects (date / description / amount / Cr) so the parsing pipeline can be
exercised end to end without anyone's financial data in the repo.

Usage: python tests/fixtures/make_statements.py OUT_DIR
"""

from __future__ import annotations

import sys
from pathlib import Path

import pikepdf
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas

TXNS = [
    ("03/10/2026", "SWIGGY BANGALORE", "645.00", ""),
    ("05/10/2026", "AMAZON PAY INDIA PVT LTD", "4,210.50", ""),
    ("09/10/2026", "UBER INDIA SYSTEMS", "382.00", ""),
    ("12/10/2026", "BESCOM ELECTRICITY BILL", "2,100.00", ""),
    ("15/10/2026", "BIGBASKET SUPERMARKET", "3,105.75", ""),
    ("18/10/2026", "MAKEMYTRIP INDIA FLIGHT", "12,450.00", ""),
    ("21/10/2026", "NETFLIX COM", "649.00", ""),
    ("25/10/2026", "REFUND AMAZON", "499.00", "Cr"),
]

HEADERS = {
    "hdfc": ["HDFC Bank Credit Card Statement", "Card No: XXXX XXXX XXXX 1234",
             "Statement Date: 02/11/2026"],
    "axis": ["Axis Bank Credit Card Statement", "Card No: XXXX XXXX XXXX 5678",
             "Statement Period: 01/10/2026 - 31/10/2026"],
    "icici": ["ICICI Bank Credit Card Statement", "Card No: XXXX XXXX XXXX 9012"],
    "sbi": ["SBI Card Credit Card Statement", "Card Number: XXXX XXXX XXXX 3456",
            "Statement Date: 02 Nov 2026"],
    "unsupported": ["Example Cooperative Bank Card Statement", "Card No: XXXX XXXX XXXX 0000"],
}

# Debits in TXNS, as a statement's own summary box would print them.
DECLARED_SPEND = 23542.25


def make_pdf(path: Path, bank: str, password: str | None = None, *,
             declared_spend: float | None = None, only_first: int | None = None) -> Path:
    """``declared_spend`` prints a summary total; ``only_first`` writes just the
    first N transactions, so a parse that misses rows can be simulated."""
    path.parent.mkdir(parents=True, exist_ok=True)
    plain = path.with_suffix(".plain.pdf") if password else path
    c = canvas.Canvas(str(plain), pagesize=A4)
    y = 800
    for line in HEADERS[bank]:
        c.drawString(40, y, line)
        y -= 18
    y -= 10
    c.drawString(40, y, "Date        Transaction Details                    Amount (Rs)")
    y -= 18
    if declared_spend is not None:
        c.drawString(40, y, f"Total Spends  Rs. {declared_spend:,.2f}")
        y -= 16
    for d, desc, amt, cr in (TXNS[:only_first] if only_first else TXNS):
        if bank == "sbi":
            dd, mm, yyyy = d.split("/")
            month = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep",
                     "Oct", "Nov", "Dec"][int(mm) - 1]
            line = f"{dd} {month} {yyyy[2:]}  {desc}  {amt} {cr or 'D'}"
        elif bank == "icici":
            line = f"{d}  {d}  {desc}  {amt} {cr}".rstrip()
        else:
            line = f"{d}  {desc}  {amt} {cr}".rstrip()
        c.drawString(40, y, line)
        y -= 16
    c.showPage()
    c.save()
    if password:
        with pikepdf.open(str(plain)) as pdf:
            pdf.save(str(path), encryption=pikepdf.Encryption(owner=password, user=password))
        plain.unlink()
    return path


# ── one synthetic statement per supported bank ───────────────────────────────
# Row layouts follow what each parser documents, not copies of real statements.

ALL_BANKS = ("hdfc", "icici", "sbi", "axis", "kotak", "yes", "csb", "federal", "idfc_first")

# Two identical metro fares on one day: both are real purchases.
BANK_TXNS = TXNS[:7] + [("22/10/2026", "NAMMA METRO RECHARGE", "50.00", "")] * 2 + [
    ("25/10/2026", "REFUND AMAZON", "499.00", "Cr"),
    ("28/10/2026", "PAYMENT RECEIVED THANK YOU", "10,000.00", "Cr"),
]
BANK_SPEND, BANK_CREDITS = 23642.25, 10499.00

_TITLES = {
    "hdfc": "HDFC Bank Credit Card Statement", "icici": "ICICI Bank Credit Card Statement",
    "sbi": "SBI Card Monthly Statement", "axis": "Axis Bank Credit Card Statement",
    "kotak": "Kotak Mahindra Bank Credit Card Statement", "yes": "YES BANK Credit Card Statement",
    "csb": "Edge CSB Bank RuPay Credit Card Statement", "federal": "Scapia Federal Bank Credit Card Statement",
    "idfc_first": "IDFC FIRST Bank Credit Card Statement",
}


def _bank_rows(bank: str, txns) -> list[str]:
    def mon(d, year4=False):
        dd, mm, yyyy = d.split("/")
        return f"{dd} {['Oct', 'Nov'][int(mm) - 10]} {yyyy if year4 else yyyy[2:]}"

    def row(d, desc, amt, cr):
        if bank == "hdfc":
            return f"{d}| 14:05 {desc} {'+ ' if cr else ''}C {amt}"
        if bank == "icici":
            return f"{d} {d} {desc} {amt} {cr}".rstrip()
        if bank == "sbi":
            return f"{mon(d)} {desc} {amt} {'C' if cr else 'D'}"
        if bank == "kotak":
            return f"{d} {desc} {amt} {cr}".rstrip()
        if bank == "csb":
            return f"{mon(d, True)} {desc} Rs. {amt}"
        if bank == "federal":
            return f"{d.replace('/', '-')} {desc} 356 {amt} {cr or 'Dr'}"
        if bank == "idfc_first":
            return f"{mon(d)} {desc} {amt} {'CR' if cr else 'DR'}"
        return f"{d} {desc} {amt} {cr or 'Dr'}"  # axis, yes

    if bank == "idfc_first":
        return (["Purchases, EMIs & Other Debits"] + [row(*t) for t in txns if not t[3]]
                + ["Payments & Other Credits"] + [row(*t) for t in txns if t[3]])
    rows = [row(*t) for t in txns]
    if bank == "csb":  # the time sits on its own line
        rows = [x for r in rows for x in (r, "02:05 PM")] + ["End of Transactions"]
    return rows


def make_bank_statement(path: Path, bank: str, *, drop: int = 0, totals: bool = True) -> Path:
    """A statement in ``bank``'s layout. ``drop`` leaves out that many purchases while
    the summary still counts them; ``totals=False`` prints no summary at all."""
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [_TITLES[bank], "Card Number: XXXX XXXX XXXX 1234", "Statement Date: 02 Nov 2026"]
    if totals and bank == "csb":
        lines += [f"Spends Rs. {BANK_SPEND:,.2f}"]
    elif totals:
        lines += [f"Total Purchases Rs. {BANK_SPEND:,.2f}", f"Payments and Credits Rs. {BANK_CREDITS:,.2f}"]
    c = canvas.Canvas(str(path), pagesize=A4)
    y = 800
    for line in lines + [""] + _bank_rows(bank, BANK_TXNS[drop:]):
        c.drawString(40, y, line)
        y -= 16
    c.save()
    return path


# ── the sample behind "Try the sample" ────────────────────────────────────────

def make_samples(out_dir: Path) -> None:
    """Three months of invented spending, marked SAMPLE on every page."""
    monthly = [("02", "SWIGGY BANGALORE", 640), ("03", "BIGBASKET SUPERMARKET", 2890), ("04", "UBER INDIA SYSTEMS", 320),
               ("06", "NETFLIX COM", 649), ("08", "ZOMATO ONLINE ORDER", 780), ("09", "AMAZON PAY INDIA PVT LTD", 3450),
               ("12", "BESCOM ELECTRICITY BILL", 2100), ("14", "SWIGGY INSTAMART", 1240), ("16", "AIRTEL POSTPAID", 999),
               ("19", "FLIPKART INTERNET", 2199), ("21", "NAMMA METRO RECHARGE", 50), ("21", "NAMMA METRO RECHARGE", 50),
               ("24", "APOLLO PHARMACY", 760)]
    extra = {"sep": [("27", "MAKEMYTRIP INDIA FLIGHT", 9850)], "oct": [("26", "CROMA ELECTRONICS", 15990)],
             "nov": [("23", "BOOKMYSHOW", 1180)]}
    out_dir.mkdir(parents=True, exist_ok=True)
    for i, (name, mm) in enumerate((("sep", "09"), ("oct", "10"), ("nov", "11"))):
        # Prices move a little each month, except subscriptions.
        rows = [(d, desc, amt if "NETFLIX" in desc or "AIRTEL" in desc or "METRO" in desc else round(amt * (1 + 0.09 * i), 2))
                for d, desc, amt in monthly + extra[name]]
        spend = sum(r[2] for r in rows)
        c = canvas.Canvas(str(out_dir / f"sample-{name}.pdf"), pagesize=A4, invariant=1)
        c.setTitle("SAMPLE - not a real statement")
        lines = ["SAMPLE - NOT A REAL STATEMENT. All transactions are invented.", "SBI Card style layout",
                 f"Statement Date: 30 {name.title()} 2026", f"Total Purchases Rs. {spend:,.2f}",
                 "Payments and Credits Rs. 20,000.00", ""]
        lines += [f"{d} {name.title()} 26 {desc} {amt:,.2f} D" for d, desc, amt in sorted(rows)]
        lines += [f"28 {name.title()} 26 PAYMENT RECEIVED THANK YOU 20,000.00 C"]
        for k, line in enumerate(lines):
            c.drawString(40, 800 - 18 * k, line)
        c.save()


def main(out: str) -> None:
    out_dir = Path(out)
    for bank in ALL_BANKS:
        make_bank_statement(out_dir / "all_banks" / f"{bank}.pdf", bank)
    for bank in HEADERS:
        make_pdf(out_dir / bank / f"{bank}_2026_10.pdf", bank)
    make_pdf(out_dir / "hdfc" / "hdfc_locked.pdf", "hdfc", password="MADH0101")
    print(f"Wrote fixtures to {out_dir}")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "fixtures_out")
