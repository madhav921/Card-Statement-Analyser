"""Gmail one-click import, PDF password hints and the owner plan."""

from __future__ import annotations

import base64
import sys
from pathlib import Path

import anyio
import httpx
import pytest

pytest.importorskip("sqlalchemy")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "fixtures"))
from make_statements import DECLARED_SPEND, make_pdf  # noqa: E402

from stmtforge.cloud import gmail_sync as gm  # noqa: E402
from stmtforge.cloud.accounts import Accounts  # noqa: E402
from stmtforge.cloud.db import get_engine, init_db, user_secrets  # noqa: E402
from stmtforge.cloud.ops import Quotas  # noqa: E402
from stmtforge.cloud.repo import Repo  # noqa: E402
from stmtforge.cloud.settings import PlanLimits, Settings  # noqa: E402
from stmtforge.mcp.billing import EVENT_PARSE  # noqa: E402

OWNER = "owner@example.com"


def _settings(tmp_path) -> Settings:
    return Settings(base_url="http://test", database_url=f"sqlite:///{tmp_path}/g.db", redis_url=None,
                    secret_key=b"s" * 32, data_key=b"d" * 32, google_client_id="cid",
                    google_client_secret="csec", dev_login=False, razorpay_key_id=None,
                    razorpay_key_secret=None, razorpay_plan_id=None, razorpay_webhook_secret=None,
                    metrics_token=None, android_package=None, owner_emails=frozenset({OWNER}),
                    plans={"free": PlanLimits("free", 1, 1, 0), "pro": PlanLimits("pro", 100, 1000, 199),
                           "owner": PlanLimits("owner", 10**9, 10**9, 0)})


@pytest.fixture()
def env(tmp_path):
    s = _settings(tmp_path)
    engine = get_engine(s.database_url)
    init_db(engine)
    repo = Repo(engine, s.data_key, s.secret_key, s.owner_emails, allow_dev_owner=False)
    accounts = Accounts(repo, Quotas(repo, s))
    return s, repo, accounts


# ── owner plan ───────────────────────────────────────────────────────────────

def test_owner_gets_unlimited_plan(env):
    s, repo, accounts = env
    owner = repo.upsert_google_user("google-sub-1", OWNER.upper(), "Owner")
    assert owner["plan"] == "owner"
    for _ in range(5):  # far beyond the free limit of 1
        anyio.run(accounts.quotas.check, owner, EVENT_PARSE)
        anyio.run(accounts.quotas.record, owner, EVENT_PARSE)
    assert anyio.run(accounts.quotas.summary, owner)["plan"] == "owner"


def test_owner_requires_real_google_identity(env):
    s, repo, _ = env
    fake = repo.upsert_google_user("dev:" + OWNER, OWNER, "x")
    assert fake["plan"] == "free"
    other = repo.upsert_google_user("g-2", "someone@example.com", "y")
    assert other["plan"] == "free"


# ── password hints ───────────────────────────────────────────────────────────

def test_password_candidates_cover_bank_conventions():
    p = gm.clean_profile({"name": "Madhav P", "dob": "01-02-1999", "pan": "abcde1234f",
                          "card_last4": ["xx 4321"], "custom": ["Secret1"]})
    pw = gm.password_candidates(p)
    for expected in ("MADH0102", "madh0102", "01021999", "010219994321", "ABCDE1234F", "Secret1"):
        assert expected in pw
    assert len(pw) <= gm.MAX_PASSWORDS
    shown = gm.public_profile(p)
    assert "1999" not in str(shown["dob"]) and "1234" not in str(shown["pan"])


@pytest.mark.parametrize("bad", [{"dob": "1999"}, {"pan": "123"}])
def test_profile_validation(bad):
    with pytest.raises(ValueError):
        gm.clean_profile(bad)


def test_secrets_encrypted_at_rest(env):
    s, repo, _ = env
    u = repo.upsert_google_user("g-3", "a@example.com", "A")
    repo.set_gmail_link(u["id"], "a@gmail.com", "1//refresh-token-value")
    repo.set_pdf_profile(u["id"], {"dob": "01021999"})
    with repo.engine.connect() as c:
        row = dict(c.execute(user_secrets.select()).mappings().first())
    assert "refresh-token-value" not in str(row) and "01021999" not in str(row)
    assert repo.gmail_link(u["id"])["refresh_token"] == "1//refresh-token-value"
    assert repo.pdf_profile(u["id"]) == {"dob": "01021999"}
    repo.clear_gmail_link(u["id"])
    assert repo.gmail_link(u["id"]) is None


# ── sync against a fake Gmail API ────────────────────────────────────────────

def _fake_gmail(tmp_path, password=None, *, declared=None, only_first=None, size=None):
    hdfc = make_pdf(tmp_path / "hdfc.pdf", "hdfc", password=password,
                    declared_spend=declared, only_first=only_first).read_bytes()
    b64 = base64.urlsafe_b64encode(hdfc).decode()

    def msg(mid, sender, subject):
        return {"id": mid, "snippet": "", "payload": {"headers": [
            {"name": "From", "value": f"Bank <{sender}>"}, {"name": "Subject", "value": subject},
            {"name": "Date", "value": "Mon, 02 Nov 2026 10:00:00 +0530"}],
            "parts": [{"filename": "statement.pdf",
                       "body": {"attachmentId": "att", "size": size or len(hdfc)}}]}}

    msgs = {"m1": msg("m1", "alerts@hdfcbank.net", "Your HDFC Bank Credit Card Statement"),
            "m2": msg("m2", "promo@shop.example", "Credit card statement offer"),
            "m3": msg("m3", "alerts@hdfcbank.net", "Your savings account statement")}
    calls = {"list": 0}

    def handler(request: httpx.Request):
        url = str(request.url)
        if url.startswith(gm.GOOGLE_TOKEN):
            return httpx.Response(200, json={"access_token": "at", "expires_in": 3600})
        assert request.headers["authorization"] == "Bearer at"
        if url.split("?")[0].endswith("/messages"):
            calls["list"] += 1
            q = request.url.params["q"]
            # Same shape as the local fetcher's query: senders are filtered after
            # the search, never narrowed inside it.
            assert "from:" not in q
            assert all(x in q for x in ("has:attachment", "filename:pdf", "after:",
                                        '"credit card statement"'))
            return httpx.Response(200, json={"messages": [{"id": k} for k in msgs]})
        if "/attachments/" in url:
            return httpx.Response(200, json={"data": b64})
        mid = url.split("/messages/")[1].split("?")[0]
        return httpx.Response(200, json=msgs[mid])

    return httpx.MockTransport(handler), calls


def _patch_client(monkeypatch, transport):
    real = httpx.AsyncClient
    monkeypatch.setattr(gm.httpx, "AsyncClient", lambda **kw: real(transport=transport, **kw))


def test_gmail_sync_imports_only_statements_once(env, tmp_path, monkeypatch):
    s, repo, accounts = env
    transport, calls = _fake_gmail(tmp_path)
    _patch_client(monkeypatch, transport)
    user = repo.upsert_google_user("g-4", "b@example.com", "B")
    repo.set_gmail_link(user["id"], "b@gmail.com", "rt")
    sync = gm.GmailSync(repo, accounts, s)

    first = anyio.run(sync.sync, user)
    assert first["counts"]["imported"] == 1, first
    assert first["counts"]["skipped"] == 2 and first["done"]
    # Every message scanned is accounted for, with a reason when it was skipped.
    assert first["found"] == 3
    assert len(first["results"]) == 3
    reasons = {r["status"]: r.get("reason", "") for r in first["results"]}
    assert "not on the bank list" in reasons["skipped"] or "Not a credit card" in reasons["skipped"]
    assert all(r.get("subject") for r in first["results"])
    assert len(repo.list_statements(user["id"])) == 1
    assert repo.gmail_link(user["id"])["last_sync"]

    second = anyio.run(sync.sync, user)          # nothing new to do
    assert sum(second["counts"].values()) == 0 and calls["list"] == 2


def test_gmail_sync_locked_pdf_retried_after_hints(env, tmp_path, monkeypatch):
    s, repo, accounts = env
    transport, _ = _fake_gmail(tmp_path, password="MADH0102")
    _patch_client(monkeypatch, transport)
    user = repo.upsert_google_user("g-5", "c@example.com", "C")
    repo.set_gmail_link(user["id"], "c@gmail.com", "rt")
    sync = gm.GmailSync(repo, accounts, s)

    locked = anyio.run(sync.sync, user)
    assert locked["counts"]["locked"] == 1
    repo.set_pdf_profile(user["id"], gm.clean_profile({"name": "Madhav", "dob": "01021999"}))
    retried = anyio.run(sync.sync, user)
    assert retried["counts"]["imported"] == 1, retried


def test_revoked_grant_unlinks(env, monkeypatch):
    s, repo, accounts = env
    transport = httpx.MockTransport(lambda r: httpx.Response(400, json={"error": "invalid_grant"}))
    _patch_client(monkeypatch, transport)
    user = repo.upsert_google_user("g-6", "d@example.com", "D")
    repo.set_gmail_link(user["id"], "d@gmail.com", "rt")
    with pytest.raises(gm.GmailError):
        anyio.run(gm.GmailSync(repo, accounts, s).sync, user)
    assert repo.gmail_link(user["id"]) is None


def test_skipped_messages_say_why(env, tmp_path, monkeypatch):
    s, repo, accounts = env
    transport, _ = _fake_gmail(tmp_path)
    _patch_client(monkeypatch, transport)
    user = repo.upsert_google_user("g-7", "e@example.com", "E")
    repo.set_gmail_link(user["id"], "e@gmail.com", "rt")
    out = anyio.run(gm.GmailSync(repo, accounts, s).sync, user)
    by_subject = {r["subject"]: r for r in out["results"]}
    promo = by_subject["Credit card statement offer"]
    assert promo["status"] == "skipped" and "not on the bank list" in promo["reason"]
    savings = by_subject["Your savings account statement"]
    assert savings["status"] == "skipped" and "savings" in savings["reason"].lower()


def test_gmail_attachment_larger_than_the_upload_cap_still_imports(env, tmp_path, monkeypatch):
    """Vercel caps request bodies, not statements fetched server-side."""
    s, repo, accounts = env
    monkeypatch.setattr(gm.service, "MAX_UPLOAD_PDF_BYTES", 1024)
    transport, _ = _fake_gmail(tmp_path)
    _patch_client(monkeypatch, transport)
    user = repo.upsert_google_user("g-8", "f@example.com", "F")
    repo.set_gmail_link(user["id"], "f@gmail.com", "rt")
    out = anyio.run(gm.GmailSync(repo, accounts, s).sync, user)
    assert out["counts"].get("imported") == 1, out["results"]


def test_incomplete_parse_is_flagged_not_silent(env, tmp_path, monkeypatch):
    """A statement that declares more spend than we could read must say so."""
    s, repo, accounts = env
    transport, _ = _fake_gmail(tmp_path, declared=DECLARED_SPEND, only_first=2)
    _patch_client(monkeypatch, transport)
    user = repo.upsert_google_user("g-9", "g@example.com", "G")
    repo.set_gmail_link(user["id"], "g@gmail.com", "rt")
    out = anyio.run(gm.GmailSync(repo, accounts, s).sync, user)
    imported = [r for r in out["results"] if r["status"] == "imported"]
    assert imported and "probably missing" in imported[0]["reason"]
    assert imported[0]["transactions"] == 2


def test_full_parse_has_no_warning(env, tmp_path, monkeypatch):
    s, repo, accounts = env
    transport, _ = _fake_gmail(tmp_path, declared=DECLARED_SPEND)
    _patch_client(monkeypatch, transport)
    user = repo.upsert_google_user("g-10", "h@example.com", "H")
    repo.set_gmail_link(user["id"], "h@gmail.com", "rt")
    out = anyio.run(gm.GmailSync(repo, accounts, s).sync, user)
    imported = [r for r in out["results"] if r["status"] == "imported"]
    assert imported and not imported[0].get("reason")
    assert imported[0]["transactions"] == 8


def test_recheck_clears_earlier_skips(env, tmp_path, monkeypatch):
    """Statements skipped or locked before get another look; imports do not."""
    s, repo, accounts = env
    transport, _ = _fake_gmail(tmp_path)
    _patch_client(monkeypatch, transport)
    user = repo.upsert_google_user("g-11", "i@example.com", "I")
    repo.set_gmail_link(user["id"], "i@gmail.com", "rt")
    sync = gm.GmailSync(repo, accounts, s)
    anyio.run(sync.sync, user)
    assert repo.gmail_seen_counts(user["id"]) == {"imported": 1, "skipped": 2}

    again = anyio.run(lambda: sync.sync(user, False, None, True))
    assert again["counts"].get("skipped") == 2          # the two skips were re-read
    assert "imported" not in again["counts"]            # the import was left alone
    assert repo.gmail_seen_counts(user["id"]) == {"imported": 1, "skipped": 2}


def test_insights_report_movement_and_recurring():
    from stmtforge.mcp import service
    txns = []
    for month, netflix in (("08", 649), ("09", 649), ("10", 649)):
        txns += [{"date": f"2026-{month}-05", "description": "NETFLIX", "merchant": "netflix",
                  "amount": netflix, "type": "debit", "category": "Subscriptions"}]
    txns += [{"date": "2026-09-10", "description": "SWIGGY", "merchant": "swiggy",
              "amount": 1000, "type": "debit", "category": "Food & Dining"},
             {"date": "2026-10-10", "description": "SWIGGY", "merchant": "swiggy",
              "amount": 3000, "type": "debit", "category": "Food & Dining"}]
    out = service.spend_insights(txns)
    kinds = {n["kind"] for n in out["notes"]}
    assert {"month_on_month", "category_move", "peak_month"} <= kinds
    rec = {r["merchant"]: r for r in out["recurring"]}
    assert rec["netflix"]["months_active"] == 3
    assert rec["netflix"]["estimated_annual"] == 649 * 12
    assert "swiggy" not in rec          # only two months, not recurring yet
