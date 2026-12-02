"""Regression tests for the PR #1 review findings (each failed before its fix)."""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path

import pytest
import yaml

pytest.importorskip("sqlalchemy")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "fixtures"))

from mcp.server.auth.provider import RegistrationError  # noqa: E402
from mcp.shared.auth import OAuthClientInformationFull  # noqa: E402

from stmtforge.cloud.accounts import Accounts  # noqa: E402
from stmtforge.cloud.auth import StmtForgeOAuthProvider, is_allowed_redirect_uri  # noqa: E402
from stmtforge.cloud.db import get_engine, init_db  # noqa: E402
from stmtforge.cloud.ops import Quotas  # noqa: E402
from stmtforge.cloud.repo import Repo  # noqa: E402
from stmtforge.cloud.settings import PlanLimits, Settings  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]


def _settings(tmp_path) -> Settings:
    return Settings(base_url="http://test", database_url=f"sqlite:///{tmp_path}/t.db", redis_url=None,
                    secret_key=b"s" * 32, data_key=b"d" * 32, google_client_id=None,
                    google_client_secret=None, dev_login=True, razorpay_key_id=None,
                    razorpay_key_secret=None, razorpay_plan_id=None,
                    razorpay_webhook_secret="whsec", metrics_token=None, android_package=None,
                    plans={"free": PlanLimits("free", 5, 30, 0), "pro": PlanLimits("pro", 100, 1000, 199)})


@pytest.fixture()
def env(tmp_path):
    s = _settings(tmp_path)
    engine = get_engine(s.database_url)
    init_db(engine)
    repo = Repo(engine, s.data_key, s.secret_key)
    return s, repo


# ── P1: loopback redirect check ─────────────────────────────────────────────

@pytest.mark.parametrize("uri,ok", [
    ("https://claude.ai/api/mcp/auth_callback", True),
    ("http://localhost:33418/callback", True),
    ("http://127.0.0.1:9000/cb", True),
    ("http://[::1]:9000/cb", True),
    ("cursor.anysphere://oauth/callback", True),
    ("http://localhost.attacker.com/cb", False),
    ("http://127.0.0.1.nip.io/cb", False),
    ("http://localhost@attacker.com/cb", False),
    ("http://attacker.com/cb", False),
    ("https://claude.ai/cb#frag", False),
    ("javascript:alert(1)", False),
    ("data:text/html,hi", False),
    ("myapp:/cb", False),
])
def test_redirect_uri_rules(uri, ok):
    assert is_allowed_redirect_uri(uri) is ok


def test_register_rejects_prefix_spoofed_localhost(env):
    s, repo = env
    provider = StmtForgeOAuthProvider(repo, s)
    bad = OAuthClientInformationFull(client_id="c1", redirect_uris=["http://localhost.attacker.com/cb"])
    with pytest.raises(RegistrationError):
        asyncio.run(provider.register_client(bad))
    assert repo.get_client("c1") is None


# ── P2: Grafana default password / public route ─────────────────────────────

def test_grafana_has_no_default_password_and_is_not_public():
    compose = yaml.safe_load((ROOT / "deploy/docker-compose.yml").read_text())
    pw = compose["services"]["grafana"]["environment"]["GF_SECURITY_ADMIN_PASSWORD"]
    assert ":?" in pw and "change-me" not in pw
    ports = compose["services"]["grafana"].get("ports", [])
    assert all(str(p).startswith("127.0.0.1:") for p in ports)
    assert "grafana" not in (ROOT / "deploy/Caddyfile").read_text()


# ── P2: concurrent duplicate upload must not consume quota ──────────────────

def test_race_duplicate_upload_is_free(env, monkeypatch):
    from make_statements import make_pdf
    s, repo = env
    accounts = Accounts(repo, Quotas(repo, s))
    user = repo.upsert_google_user("g1", "race@example.com", "R")
    pdf = make_pdf(Path(os.environ.get("TMPDIR", "/tmp")) / "race.pdf", "hdfc").read_bytes()

    asyncio.run(accounts.upload_statement(user, pdf, None, None, "web"))
    assert repo.get_usage(user["id"]).get("statement-parse") == 1
    # Simulate the race: the second request's early duplicate check ran before
    # the first request saved, so it parses and reaches save_statement.
    monkeypatch.setattr(repo, "find_statement_by_fingerprint", lambda *a: None)
    res = asyncio.run(accounts.upload_statement(user, pdf, None, None, "web"))
    assert res["duplicate"] is True
    assert repo.get_usage(user["id"]).get("statement-parse") == 1


# ── P2: webhook retry after a failed plan update ────────────────────────────

def test_webhook_retry_applies_plan_after_failure(env, monkeypatch):
    import hashlib
    import hmac
    import time

    from starlette.applications import Starlette
    from starlette.testclient import TestClient

    from stmtforge.cloud.api import build_api_routes
    from stmtforge.cloud.auth import WebAuth

    s, repo = env
    accounts = Accounts(repo, Quotas(repo, s))
    app = Starlette(routes=build_api_routes(repo, accounts, WebAuth(repo, s), s))
    user = repo.upsert_google_user("g2", "pay@example.com", "P")
    body = json.dumps({"event": "subscription.activated", "payload": {"subscription": {"entity": {
        "id": "sub_9", "current_end": int(time.time()) + 86400, "notes": {"user_id": user["id"]}}}}}).encode()
    headers = {"x-razorpay-signature": hmac.new(b"whsec", body, hashlib.sha256).hexdigest(),
               "x-razorpay-event-id": "evt_retry"}

    real = repo.set_plan
    calls = {"n": 0}

    def flaky(*a, **k):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("db blip")
        return real(*a, **k)

    monkeypatch.setattr(repo, "set_plan", flaky)
    client = TestClient(app, raise_server_exceptions=False)
    assert client.post("/webhooks/razorpay", content=body, headers=headers).status_code == 500
    assert repo.get_user(user["id"])["plan"] == "free"
    r = client.post("/webhooks/razorpay", content=body, headers=headers)
    assert r.json()["result"] == "pro"
    assert repo.get_user(user["id"])["plan"] == "pro"
    assert client.post("/webhooks/razorpay", content=body, headers=headers).json()["result"] == "duplicate"
