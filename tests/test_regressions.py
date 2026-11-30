"""Regression tests for bugs fixed alongside the MCP / cloud work."""

import subprocess
import sys
from pathlib import Path

import pandas as pd

from stmtforge.suggestor.report import DISCLAIMER
from stmtforge.suggestor.spend_vector import build_spend_vector_from_df


def test_disclaimer_printed_once():
    assert DISCLAIMER.count("DISCLAIMER") == 1


def test_non_rewardable_spend_excluded():
    df = pd.DataFrame([
        {"date": "2026-10-01", "description": "SWIGGY", "amount": 1000, "type": "debit", "category": "Food & Dining"},
        {"date": "2026-10-02", "description": "HPCL", "amount": 5000, "type": "debit", "category": "Fuel"},
        {"date": "2026-10-03", "description": "EMI", "amount": 9000, "type": "debit", "category": "EMI & Fees"},
    ])
    sv = build_spend_vector_from_df(df, months=1)
    assert sv.categories == {"Food & Dining": 1000}


def test_suggest_cli_reads_pipeline_db(tmp_path, monkeypatch):
    """`stmtforge suggest` used a stale DB filename and a non-existent API."""
    fixtures = Path(__file__).parent / "fixtures"
    sys.path.insert(0, str(fixtures))
    from make_statements import make_pdf

    env = {"STMTFORGE_PROJECT_DIR": str(tmp_path), "PATH": str(Path(sys.executable).parent) + ":/usr/bin:/bin"}
    run = lambda *a: subprocess.run([sys.executable, "-m", "stmtforge.cli", *a], cwd=tmp_path,
                                    env={**env, **{k: v for k, v in __import__("os").environ.items() if k.startswith("STMTFORGE_CARDS")}},
                                    capture_output=True, text=True, timeout=180)
    assert run("init").returncode == 0
    make_pdf(tmp_path / "data" / "raw_pdfs" / "hdfc" / "s.pdf", "hdfc")
    assert run("run", "--local").returncode == 0
    out = run("suggest", "--months", "3", "--top", "2")
    assert out.returncode == 0, out.stderr
    assert "#1" in out.stdout and out.stdout.count("DISCLAIMER") == 1
