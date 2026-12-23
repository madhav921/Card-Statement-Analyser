"""The page: works end to end, keeps nothing, and answers only its own user."""

from __future__ import annotations

import base64
import logging
import sys
import tempfile
from pathlib import Path

import pytest
from starlette.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "tests" / "fixtures"), str(ROOT / "deploy" / "vercel")]
from make_statements import DECLARED_SPEND, make_bank_statement, make_pdf  # noqa: E402

from stmtforge.web.app import create_app  # noqa: E402

LOCAL = "http://127.0.0.1:8765"


@pytest.fixture()
def page():
    return TestClient(create_app(), base_url=LOCAL)


def send(client, path, password="", **headers):
    body = {"pdf_base64": base64.b64encode(Path(path).read_bytes()).decode(), "password": password}
    return client.post("/api/parse", json=body, headers=headers)


def test_upload_to_answer(page, tmp_path):
    r = send(page, make_bank_statement(tmp_path / "s.pdf", "hdfc")).json()
    assert r["reconciliation"]["status"] == "matched" and len(r["transactions"]) == 11
    out = page.post("/api/analyse", json={"transactions": r["transactions"], "n_cards": 2}).json()
    assert out["summary"]["debit_count"] == 9 and len(out["ranking"]["recommendations"]) == 6
    assert out["combination"]["n_cards"] == 2
    best = page.post("/api/best-card", json={"merchant": "Swiggy", "amount": "500", "my_cards": ["axis_ace"]}).json()
    assert best["best_of_my_cards"]["card_id"] == "axis_ace"


def test_plain_errors(page, tmp_path):
    locked = make_pdf(tmp_path / "l.pdf", "hdfc", password="MADH0101")
    assert "needs a password" in send(page, locked).json()["error"]
    assert "did not open" in send(page, locked, "nope").json()["error"]
    assert send(page, locked, "MADH0101").status_code == 200
    (tmp_path / "x.pdf").write_bytes(b"hello")
    assert send(page, tmp_path / "x.pdf").json()["error"] == "This file is not a PDF."
    (tmp_path / "y.pdf").write_bytes(b"%PDF-1.4 broken")
    assert "damaged" in send(page, tmp_path / "y.pdf").json()["error"]
    assert "don't support this bank" in send(page, make_pdf(tmp_path / "u.pdf", "unsupported")).json()["warnings"][0]
    short = send(page, make_pdf(tmp_path / "s.pdf", "axis", declared_spend=DECLARED_SPEND * 2)).json()
    assert "probably missing" in short["warnings"][0]


def test_nothing_is_left_behind(page, tmp_path, monkeypatch, caplog):
    work = tmp_path / "work"
    temp = tmp_path / "temp"
    work.mkdir(), temp.mkdir()
    monkeypatch.chdir(work)
    monkeypatch.setattr(tempfile, "tempdir", str(temp))
    caplog.set_level(logging.DEBUG)
    locked = make_pdf(tmp_path / "l.pdf", "hdfc", password="MADH0101")
    for password in ("nope", "MADH0101"):
        r = send(page, locked, password)
        assert "set-cookie" not in r.headers and r.headers["cache-control"] == "no-store"
    page.post("/api/analyse", json={"transactions": r.json()["transactions"]})
    assert not list(work.iterdir()) and not list(temp.iterdir())
    ours = " ".join(x.getMessage() for x in caplog.records if x.name.startswith("stmtforge"))
    assert "SWIGGY" not in ours and "MADH0101" not in ours


@pytest.mark.parametrize("host", ["evil.example", "127.0.0.1.evil.example", "localhost.evil.example", "192.168.1.5", ""])
def test_other_sites_cannot_reach_the_local_page(page, host):
    assert page.get("/", headers={"host": host}).status_code == 403          # DNS rebinding
    assert page.post("/api/analyse", json={}, headers={"host": host}).status_code == 403


def test_cross_site_posts_are_refused(page):
    assert page.post("/api/analyse", json={}, headers={"origin": "https://evil.example"}).status_code == 403
    assert page.post("/api/analyse", json={}, headers={"origin": "null"}).status_code == 403
    # What an HTML form can send without a preflight
    r = page.post("/api/analyse", content='{"transactions":[]}', headers={"content-type": "text/plain"})
    assert r.status_code == 400 and "access-control-allow-origin" not in r.headers


def test_limits_and_bad_input(page):
    assert page.post("/api/parse", content=b"{" + b" " * (15 * 1024 * 1024),
                     headers={"content-type": "application/json"}).status_code == 413
    many = [{"date": "2026-10-01", "description": "x", "amount": 1, "type": "debit"}] * 5001
    assert "At most" in page.post("/api/analyse", json={"transactions": many}).json()["error"]
    for bad in ([1], [{"amount": "x"}], "no", [], [{"amount": None}]):
        assert page.post("/api/analyse", json={"transactions": bad}).status_code == 400
    ok = [{"date": "2026-10-01", "description": "SWIGGY", "amount": 100, "type": "debit"}]
    for field, value in (("max_fee", "abc"), ("n_cards", 99), ("max_fee", -1)):
        assert page.post("/api/analyse", json={"transactions": ok, field: value}).status_code == 400


def test_unexpected_errors_reveal_nothing(page, monkeypatch, caplog):
    from stmtforge.web import app
    monkeypatch.setattr(app.service, "summarize_spend", lambda *a: 1 / 0 if a else None)
    ok = [{"date": "2026-10-01", "description": "SECRET SHOP", "amount": 100, "type": "debit"}]
    r = page.post("/api/analyse", json={"transactions": ok})
    assert r.status_code == 500 and "division" not in r.text
    assert "SECRET" not in caplog.text and "ZeroDivisionError" in caplog.text


def test_headers_and_files(page):
    r = page.get("/")
    csp = r.headers["content-security-policy"]
    assert "default-src 'none'" in csp and "unsafe" not in csp and "frame-ancestors 'none'" in csp
    assert " style=" not in r.text and "<script>" not in r.text      # nothing inline
    for path in ("/static/../app.py", "/static/%2e%2e/app.py", "/static/..%2f..%2fmcp/service.py", "/app.py"):
        assert page.get(path).status_code == 404, path
    assert page.get("/api/info").json()["hosted"] is False


def test_the_command_only_listens_on_this_computer():
    source = (ROOT / "src/stmtforge/web/run.py").read_text()
    assert 'host="127.0.0.1"' in source and "0.0.0.0" not in source


@pytest.mark.skipif(not (ROOT / "deploy").exists(), reason="demo server only")
def test_public_demo():
    from hosted import build
    demo = TestClient(build(), base_url="https://demo.example", follow_redirects=False)
    assert demo.get("/api/info").json()["hosted"] is True
    assert demo.get("/").headers["strict-transport-security"]
    assert demo.get("/app").headers["location"] == "/" and "unregister" in demo.get("/sw.js").text
    codes = [demo.post("/api/parse", json={}).status_code for _ in range(21)]
    assert codes[0] == 400 and codes[-1] == 429
    assert demo.post("/api/parse", json={}, headers={"x-forwarded-for": "198.51.100.7"}).status_code == 400
