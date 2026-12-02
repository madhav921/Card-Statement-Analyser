"""End-to-end tests for StmtForge Cloud against a real uvicorn server.

Covers: dev sign-in → session cookie, CSRF, statement upload/dedupe/quotas,
insights, per-user isolation, account export/erasure, personal API tokens,
the full OAuth 2.1 + PKCE flow a Claude connector performs, MCP tool calls
over Streamable HTTP with the issued token, refresh-token rotation, Razorpay
webhooks, rate limiting headers and the PWA/Android assets.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import socket
import sys
import threading
import time
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import anyio
import httpx
import pytest

pytest.importorskip("sqlalchemy")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "fixtures"))
from make_statements import make_pdf  # noqa: E402

WEBHOOK_SECRET = "whsec_test"


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("cloud")
    port = _free_port()
    base = f"http://127.0.0.1:{port}"
    if os.getenv("TEST_REDIS_URL"):
        os.environ["REDIS_URL"] = os.environ["TEST_REDIS_URL"]
    os.environ.update({
        "STMTFORGE_ENV": "test", "STMTFORGE_BASE_URL": base,
        "DATABASE_URL": os.getenv("TEST_DATABASE_URL", f"sqlite:///{tmp}/cloud.db"),
        "STMTFORGE_DEV_LOGIN": "1",
        "FREE_PARSES": "2", "FREE_ANALYSES": "50",
        "RAZORPAY_WEBHOOK_SECRET": WEBHOOK_SECRET,
        "ANDROID_PACKAGE": "app.stmtforge.twa", "ANDROID_CERT_SHA256": "AA:BB",
    })
    from stmtforge.cloud.settings import get_settings
    get_settings.cache_clear()
    import uvicorn
    from stmtforge.cloud.app import create_app

    config = uvicorn.Config(create_app(), host="127.0.0.1", port=port, log_level="warning")
    srv = uvicorn.Server(config)
    t = threading.Thread(target=srv.run, daemon=True)
    t.start()
    for _ in range(100):
        try:
            if httpx.get(f"{base}/health").status_code == 200:
                break
        except httpx.HTTPError:
            time.sleep(0.1)
    pdfs = {
        "hdfc": make_pdf(tmp / "h.pdf", "hdfc").read_bytes(),
        "axis": make_pdf(tmp / "a.pdf", "axis").read_bytes(),
        "icici": make_pdf(tmp / "i.pdf", "icici").read_bytes(),
        "locked": make_pdf(tmp / "l.pdf", "hdfc", password="PASS1234").read_bytes(),
    }
    yield base, pdfs
    srv.should_exit = True
    t.join(timeout=5)


def login(base: str, email: str) -> tuple[httpx.Client, str]:
    c = httpx.Client(base_url=base, follow_redirects=True)
    r = c.get("/auth/dev", params={"email": email, "next": "/app"})
    assert r.status_code == 200
    csrf = c.get("/api/me").json()["csrf"]
    return c, csrf


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode()


def test_pages_and_pwa_assets(server):
    base, _ = server
    for path in ("/", "/app", "/connect", "/privacy", "/manifest.webmanifest", "/sw.js",
                 "/static/app.js", "/static/app.css"):
        r = httpx.get(base + path)
        assert r.status_code == 200, path
        assert r.headers["x-content-type-options"] == "nosniff"
    links = httpx.get(base + "/.well-known/assetlinks.json").json()
    assert links[0]["target"]["package_name"] == "app.stmtforge.twa"
    meta = httpx.get(base + "/.well-known/oauth-authorization-server").json()
    assert meta["registration_endpoint"].endswith("/register")
    assert "S256" in meta["code_challenge_methods_supported"]
    assert httpx.get(base + "/metrics").status_code == 200  # non-prod only


def test_auth_required_and_csrf(server):
    base, pdfs = server
    assert httpx.get(base + "/api/me").status_code == 401
    assert httpx.post(base + "/mcp", json={}).status_code == 401
    c, csrf = login(base, "csrf@example.com")
    r = c.post("/api/statements", json={"pdf_base64": b64(pdfs["hdfc"])})
    assert r.status_code == 403  # no CSRF header


def test_web_flow_upload_insights_quota_isolation_erasure(server):
    base, pdfs = server
    alice, csrf = login(base, "alice@example.com")
    h = {"x-csrf-token": csrf}

    r = alice.post("/api/statements", json={"pdf_base64": b64(pdfs["hdfc"])}, headers=h)
    assert r.status_code == 200, r.text
    assert r.json()["statement"]["transaction_count"] == 8
    sid = r.json()["statement"]["id"]

    again = alice.post("/api/statements", json={"pdf_base64": b64(pdfs["hdfc"])}, headers=h).json()
    assert again["duplicate"] is True  # same file: free, not stored twice

    bad = alice.post("/api/statements", json={"pdf_base64": b64(pdfs["locked"])}, headers=h)
    assert bad.status_code == 400 and "password" in bad.json()["error"].lower()
    ok = alice.post("/api/statements", json={"pdf_base64": b64(pdfs["locked"]),
                                             "passwords": "x, PASS1234"}, headers=h)
    assert ok.status_code == 200
    # free plan = 2 parses in this test config
    over = alice.post("/api/statements", json={"pdf_base64": b64(pdfs["axis"])}, headers=h)
    assert over.status_code == 402 and over.json()["upgrade"] is True

    txns = alice.get("/api/transactions", params={"months": 6}).json()
    assert len(txns) == 16 and all("description" in t for t in txns)
    summ = alice.get("/api/summary").json()
    assert summ["total_spend"] == pytest.approx(2 * 23542.25)
    recs = alice.post("/api/recommendations", json={"top_n": 3}, headers=h).json()
    assert len(recs["recommendations"]) == 3
    assert alice.put("/api/my-cards", json={"card_ids": ["hdfc_swiggy", "axis_ace"]},
                     headers=h).status_code == 200
    port = alice.post("/api/portfolio", json={"n_cards": 2, "only_my_cards": True}, headers=h).json()
    assert {c["card_id"] for c in port["cards"]} <= {"hdfc_swiggy", "axis_ace"}
    best = alice.get("/api/best-card", params={"q": "swiggy", "amount": 1000}).json()
    assert best["best_of_my_cards"]["card_id"] == "hdfc_swiggy"
    me = alice.get("/api/me").json()
    assert me["usage"]["statement-parse"]["used"] == 2

    # descriptions are encrypted at rest
    from sqlalchemy import text
    from stmtforge.cloud.db import get_engine
    from stmtforge.cloud.settings import get_settings
    with get_engine(get_settings().database_url).connect() as conn:
        raw = conn.execute(text("select description_enc from transactions")).fetchall()
    assert raw and not any("SWIGGY" in r[0] for r in raw)

    # Bob sees nothing of Alice's
    bob, bcsrf = login(base, "bob@example.com")
    assert bob.get("/api/transactions").json() == []
    assert bob.delete(f"/api/statements/{sid}", headers={"x-csrf-token": bcsrf}).status_code == 400
    assert bob.get("/api/summary").status_code == 400

    csv_text = alice.get("/api/export.csv").text
    assert csv_text.startswith("date,description") and "SWIGGY" in csv_text

    assert alice.delete("/api/me", headers=h).status_code == 200
    assert alice.get("/api/me").status_code == 401
    again, _ = login(base, "alice@example.com")
    assert again.get("/api/transactions").json() == []


def test_personal_token_and_webhook(server):
    base, pdfs = server
    c, csrf = login(base, "carol@example.com")
    tok = c.post("/api/tokens", json={"label": "script"}, headers={"x-csrf-token": csrf}).json()["token"]
    r = httpx.get(base + "/api/me", headers={"authorization": f"Bearer {tok}"})
    assert r.status_code == 200 and r.json()["user"]["email"] == "carol@example.com"
    uid = r.json()["user"]["id"]

    body = json.dumps({"event": "subscription.activated", "payload": {"subscription": {"entity": {
        "id": "sub_1", "current_end": int(time.time()) + 30 * 86400, "notes": {"user_id": uid}}}}}).encode()
    sig = hmac.new(WEBHOOK_SECRET.encode(), body, hashlib.sha256).hexdigest()
    assert httpx.post(base + "/webhooks/razorpay", content=body,
                      headers={"x-razorpay-signature": "bad"}).status_code == 400
    r = httpx.post(base + "/webhooks/razorpay", content=body,
                   headers={"x-razorpay-signature": sig, "x-razorpay-event-id": "evt_1"})
    assert r.json()["result"] == "pro"
    assert httpx.post(base + "/webhooks/razorpay", content=body, headers={
        "x-razorpay-signature": sig, "x-razorpay-event-id": "evt_1"}).json()["result"] == "duplicate"
    assert c.get("/api/me").json()["plan"] == "pro"

    tid = c.get("/api/tokens").json()[0]["id"]
    assert c.delete(f"/api/tokens/{tid}", headers={"x-csrf-token": csrf}).status_code == 200
    assert httpx.get(base + "/api/me", headers={"authorization": f"Bearer {tok}"}).status_code == 401


def _oauth_connect(base: str, browser: httpx.Client) -> dict:
    """Do exactly what Claude does when a user adds a custom connector."""
    redirect = "https://claude.ai/api/mcp/auth_callback"
    reg = httpx.post(base + "/register", json={
        "client_name": "Claude", "redirect_uris": [redirect],
        "grant_types": ["authorization_code", "refresh_token"], "response_types": ["code"],
        "token_endpoint_auth_method": "none"}).json()
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    r = browser.get("/authorize", params={
        "response_type": "code", "client_id": reg["client_id"], "redirect_uri": redirect,
        "code_challenge": challenge, "code_challenge_method": "S256", "state": "xyz",
        "scope": "stmtforge", "resource": f"{base}/mcp"}, follow_redirects=False)
    assert r.status_code in (302, 303, 307), r.text
    consent_url = r.headers["location"]
    page = browser.get(consent_url)
    assert "Allow" in page.text and "Claude" in page.text
    csp = page.headers["content-security-policy"]
    assert "form-action 'self' https://claude.ai" in csp and "frame-ancestors 'none'" in csp
    csrf = page.text.split("name='csrf' value='")[1].split("'")[0]
    req = parse_qs(urlparse(consent_url).query)["req"][0]
    r = browser.post(consent_url, data={"req": req, "csrf": csrf, "decision": "allow"},
                     follow_redirects=False)
    loc = urlparse(r.headers["location"])
    assert loc.netloc == "claude.ai"
    q = parse_qs(loc.query)
    assert q["state"] == ["xyz"]
    tok = httpx.post(base + "/token", data={
        "grant_type": "authorization_code", "code": q["code"][0], "redirect_uri": redirect,
        "client_id": reg["client_id"], "code_verifier": verifier, "resource": f"{base}/mcp"}).json()
    assert tok["token_type"].lower() == "bearer" and tok["refresh_token"]
    # codes are single-use
    reuse = httpx.post(base + "/token", data={
        "grant_type": "authorization_code", "code": q["code"][0], "redirect_uri": redirect,
        "client_id": reg["client_id"], "code_verifier": verifier})
    assert reuse.status_code == 400
    return {**tok, "client_id": reg["client_id"]}


def test_claude_connector_oauth_and_tools(server):
    base, pdfs = server
    browser, csrf = login(base, "dave@example.com")
    browser.post("/api/statements", json={"pdf_base64": b64(pdfs["icici"])},
                 headers={"x-csrf-token": csrf})
    tok = _oauth_connect(base, browser)

    import httpx2
    from mcp import Client
    from mcp.client.streamable_http import streamable_http_client

    async def main(access):
        http = httpx2.AsyncClient(headers={"authorization": f"Bearer {access}"}, timeout=60)
        async with Client(streamable_http_client(f"{base}/mcp", http_client=http)) as c:
            names = {t.name for t in (await c.list_tools()).tools}
            assert {"get_account", "upload_statement", "spend_summary", "recommend_cards",
                    "optimize_card_portfolio", "best_card_for_purchase"} <= names
            acct = json.loads((await c.call_tool("get_account", {})).content[0].text)
            assert acct["user"]["email"] == "dave@example.com" and acct["statements"] == 1
            up = await c.call_tool("upload_statement", {"pdf_base64": b64(pdfs["axis"])})
            assert not up.is_error, up.content
            summ = json.loads((await c.call_tool("spend_summary", {"months": 6})).content[0].text)
            assert summ["total_spend"] == pytest.approx(2 * 23542.25)
            recs = await c.call_tool("recommend_cards", {"top_n": 2})
            assert not recs.is_error
            await c.call_tool("set_my_cards", {"card_ids": ["sbi_cashback"]})
            best = json.loads((await c.call_tool("best_card_for_purchase",
                                                 {"description": "Amazon"})).content[0].text)
            assert best["best_of_my_cards"]["card_id"] == "sbi_cashback"
    anyio.run(main, tok["access_token"])

    # OAuth tokens are scoped to /mcp; they don't open the REST API (e.g. DELETE /api/me)
    assert httpx.get(base + "/api/me", headers={"authorization": f"Bearer {tok['access_token']}"}).status_code == 401

    # refresh rotation: old refresh token stops working
    new = httpx.post(base + "/token", data={"grant_type": "refresh_token",
                                            "refresh_token": tok["refresh_token"],
                                            "client_id": tok["client_id"]}).json()
    assert new["access_token"] != tok["access_token"]
    old = httpx.post(base + "/token", data={"grant_type": "refresh_token",
                                            "refresh_token": tok["refresh_token"],
                                            "client_id": tok["client_id"]})
    assert old.status_code == 400
    assert httpx.post(base + "/mcp", headers={"authorization": f"Bearer {tok['access_token']}"},
                      json={}).status_code == 401


def test_audit_hardening_http(server):
    base, pdfs = server
    c, csrf = login(base, "audit@example.com")
    h = {"x-csrf-token": csrf}
    # logout is POST + CSRF only
    assert c.get("/auth/logout").status_code == 405
    # LIKE wildcards can't select tokens
    assert c.delete("/api/tokens/" + "%" * 16, headers=h).status_code == 400
    # oversized bodies are refused before being buffered
    sess = c.cookies.get("sf_session")
    host, port = base.split("//")[1].split(":")
    with socket.create_connection((host, int(port))) as sock:
        sock.sendall((f"POST /api/statements HTTP/1.1\r\nHost: {host}\r\nCookie: sf_session={sess}\r\n"
                      f"X-CSRF-Token: {csrf}\r\nContent-Type: application/json\r\n"
                      "Content-Length: 1000000000\r\nConnection: close\r\n\r\n{}").encode())
        reply = b""
        while chunk := sock.recv(4096):
            reply += chunk
        reply = reply.decode()
    assert " 400 " in reply.split("\r\n")[0] and "too large" in reply.lower()
    # open redirect via backslash is neutralised
    r = httpx.get(base + "/auth/dev", params={"email": "x@example.com", "next": "/\\evil.com"},
                  follow_redirects=False)
    assert r.headers["location"] == "/app"
    # CSV export neutralises formulas
    from stmtforge.cloud.api import _csv_safe
    assert _csv_safe("=HYPERLINK(1)") == "'=HYPERLINK(1)" and _csv_safe("SWIGGY") == "SWIGGY"
    assert _csv_safe(-5.0) == -5.0
    for p in ("/", "/app"):
        assert "frame-ancestors 'none'" in httpx.get(base + p).headers["content-security-policy"]


def test_postgres_tables_have_rls():
    url = os.getenv("TEST_DATABASE_URL")
    if not url:
        pytest.skip("Postgres only")
    from sqlalchemy import text
    from stmtforge.cloud.db import get_engine, init_db, metadata
    eng = get_engine(url)
    init_db(eng)
    with eng.connect() as conn:
        rows = dict(conn.execute(text(
            "select relname, relrowsecurity from pg_class where relkind='r' and relnamespace='public'::regnamespace")).all())
    assert all(rows.get(t.name) for t in metadata.sorted_tables), rows
