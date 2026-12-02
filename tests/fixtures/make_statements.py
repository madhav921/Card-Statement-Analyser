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


def main(out: str) -> None:
    out_dir = Path(out)
    for bank in HEADERS:
        make_pdf(out_dir / bank / f"{bank}_2026_10.pdf", bank)
    make_pdf(out_dir / "hdfc" / "hdfc_locked.pdf", "hdfc", password="MADH0101")
    print(f"Wrote fixtures to {out_dir}")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "fixtures_out")
