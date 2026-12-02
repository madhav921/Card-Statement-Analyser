"""REST API for the website, PWA and Android app (same origin, cookie session;
personal API tokens also accepted as Bearer)."""

from __future__ import annotations

import base64
import binascii
import csv
import io
import json
import re
from functools import wraps

import httpx
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from stmtforge.cloud.accounts import Accounts
from stmtforge.cloud.auth import WebAuth
from stmtforge.cloud import gmail_sync as gm
from stmtforge.cloud.repo import Repo, now
from stmtforge.cloud.settings import Settings
from stmtforge.mcp import service
from stmtforge.mcp.billing import BillingError, verify_razorpay_signature

MAX_JSON = service.MAX_UPLOAD_PDF_BYTES * 2


async def read_limited(request: Request, limit: int) -> bytes:
    """Read a request body, refusing more than ``limit`` bytes without buffering it all."""
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > limit:
        raise ValueError("Request too large.")
    chunks, size = [], 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > limit:
            raise ValueError("Request too large.")
        chunks.append(chunk)
    return b"".join(chunks)


def _csv_safe(value):
    """Neutralise spreadsheet formula injection (CWE-1236) in exported cells."""
    if isinstance(value, str) and value[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + value
    return value


def build_api_routes(repo: Repo, accounts: Accounts, web: WebAuth, settings: Settings,
                     gmail: "gm.GmailSync | None" = None) -> list[Route]:
    gmail = gmail or gm.GmailSync(repo, accounts, settings)

    def endpoint(write: bool = False, auth: bool = True):
        def deco(fn):
            @wraps(fn)
            async def handler(request: Request):
                user = None
                if auth:
                    user = await web.user_from_request(request)
                    if user is None:
                        return JSONResponse({"error": "sign in required"}, status_code=401)
                    if write and not web.csrf_ok(request):
                        return JSONResponse({"error": "missing or bad CSRF token"}, status_code=403)
                try:
                    result = await fn(request, user)
                except (service.StmtForgeError, ValueError) as exc:
                    return JSONResponse({"error": str(exc)}, status_code=400)
                except BillingError as exc:
                    return JSONResponse({"error": str(exc), "upgrade": True}, status_code=402)
                if isinstance(result, Response):
                    return result
                return JSONResponse(json.loads(json.dumps(result, default=str)))
            return handler
        return deco

    async def body(request: Request) -> dict:
        raw = await read_limited(request, MAX_JSON)
        try:
            data = json.loads(raw or b"{}")
        except ValueError:
            raise ValueError("Body must be JSON.")
        if not isinstance(data, dict):
            raise ValueError("Body must be a JSON object.")
        return data

    def qint(request, name, default, lo=1, hi=36):
        try:
            return max(lo, min(hi, int(request.query_params.get(name, default))))
        except ValueError:
            return default

    # ── public ───────────────────────────────────────────────────────────────

    @endpoint(auth=False)
    async def config(request, _):
        return {"google": settings.google_enabled, "dev_login": settings.dev_login,
                "billing": settings.billing_enabled,
                "plans": {k: vars(v) for k, v in settings.plans.items()},
                "mcp_url": f"{settings.base_url}/mcp",
                "max_upload_mb": service.MAX_UPLOAD_PDF_BYTES // (1024 * 1024),
                "banks": service.supported_banks()}

    @endpoint(auth=False)
    async def cards_catalog(request, _):
        q = request.query_params
        fee = q.get("max_annual_fee")
        return await accounts._t(service.list_cards, q.get("issuer"),
                                 int(fee) if fee else None, q.get("tag"))

    # ── account ──────────────────────────────────────────────────────────────

    @endpoint()
    async def me(request, user):
        acct = await accounts.account(user)
        raw = request.cookies.get("sf_session")
        acct["csrf"] = web.signer.csrf_for(raw) if raw else None
        return acct

    @endpoint(write=True)
    async def delete_me(request, user):
        await accounts._t(repo.delete_user, user["id"])
        resp = JSONResponse({"deleted": True})
        resp.delete_cookie("sf_session", path="/")
        return resp

    @endpoint()
    async def export(request, user):
        txns = await accounts.transactions(user)
        buf = io.StringIO()
        w = csv.DictWriter(buf, fieldnames=["date", "description", "amount", "type", "category",
                                            "bank", "statement_id"])
        w.writeheader()
        w.writerows({k: _csv_safe(v) for k, v in t.items()} for t in txns)
        return Response(buf.getvalue(), media_type="text/csv", headers={
            "content-disposition": "attachment; filename=stmtforge-transactions.csv"})

    # ── statements ───────────────────────────────────────────────────────────

    @endpoint()
    async def statements(request, user):
        return await accounts.statements(user)

    @endpoint(write=True)
    async def upload(request, user):
        data = await body(request)
        try:
            pdf = base64.b64decode(str(data.get("pdf_base64", "")).split(",")[-1], validate=True)
        except (binascii.Error, ValueError):
            raise ValueError("pdf_base64 is not valid base64.")
        pw = data.get("passwords") or []
        if isinstance(pw, str):
            pw = [p.strip() for p in pw.replace("\n", ",").split(",") if p.strip()]
        saved = gm.password_candidates(await accounts._t(repo.pdf_profile, user["id"]))
        return await accounts.upload_statement(user, pdf, [*pw[:20], *saved], data.get("bank"), "web")

    @endpoint(write=True)
    async def delete_statement(request, user):
        if not await accounts.delete_statement(user, request.path_params["sid"]):
            raise ValueError("No such statement.")
        return {"deleted": request.path_params["sid"]}

    @endpoint()
    async def transactions(request, user):
        q = request.query_params
        return await accounts.transactions(
            user, months=qint(request, "months", 3), category=q.get("category") or None,
            txn_type=q.get("type") or None, limit=qint(request, "limit", 200, 1, 2000))

    @endpoint()
    async def insights(request, user):
        return await accounts.insights(user, qint(request, "months", 6))

    @endpoint()
    async def summary(request, user):
        return await accounts.summary(user, qint(request, "months", 6))

    # ── analysis ─────────────────────────────────────────────────────────────

    def _opts(d: dict, *keys):
        return {k: d[k] for k in keys if d.get(k) is not None}

    @endpoint(write=True)
    async def recommendations(request, user):
        d = await body(request)
        return await accounts.recommend(user, months=int(d.get("months", 6)), budget=d.get("budget"),
                                        **_opts(d, "max_annual_fee", "free_only", "goal", "top_n"))

    @endpoint(write=True)
    async def portfolio(request, user):
        d = await body(request)
        return await accounts.portfolio(user, months=int(d.get("months", 6)), budget=d.get("budget"),
                                        only_my_cards=bool(d.get("only_my_cards")),
                                        **_opts(d, "n_cards", "max_annual_fee_per_card", "free_only"))

    @endpoint(write=True)
    async def compare(request, user):
        d = await body(request)
        return await accounts.compare(user, list(d.get("card_ids") or []),
                                      months=int(d.get("months", 6)), budget=d.get("budget"))

    @endpoint()
    async def best_card(request, user):
        q = request.query_params
        amt = q.get("amount")
        return await accounts.best_card(user, q.get("q", ""), float(amt) if amt else None,
                                        q.get("category") or None)

    @endpoint()
    async def my_cards(request, user):
        return await accounts.my_cards(user)

    @endpoint(write=True)
    async def set_my_cards(request, user):
        d = await body(request)
        return await accounts.set_my_cards(user, list(d.get("card_ids") or []))

    # ── Gmail import & PDF password hints ────────────────────────────────────

    @endpoint()
    async def gmail_status(request, user):
        return await gmail.status(user)

    @endpoint(write=True)
    async def gmail_disconnect(request, user):
        return await gmail.disconnect(user)

    @endpoint(write=True)
    async def gmail_run(request, user):
        d = await body(request)
        months = d.get("months")
        return await gmail.sync(user, full=bool(d.get("full")),
                                months=int(months) if months else None,
                                recheck=bool(d.get("recheck")))

    @endpoint()
    async def pdf_profile(request, user):
        return gm.public_profile(await accounts._t(repo.pdf_profile, user["id"]))

    @endpoint(write=True)
    async def set_pdf_profile(request, user):
        d = await body(request)
        current = await accounts._t(repo.pdf_profile, user["id"])
        # Blank fields keep what is stored (the UI only sees masked values).
        merged = {**current, **{k: v for k, v in d.items() if v not in (None, "", [])}}
        if d.get("clear"):
            merged = {}
        profile = gm.clean_profile(merged)
        await accounts._t(repo.set_pdf_profile, user["id"], profile)
        return gm.public_profile(profile)

    # ── API tokens & connected apps ──────────────────────────────────────────

    @endpoint()
    async def tokens(request, user):
        return await accounts._t(repo.list_tokens, user["id"])

    @endpoint(write=True)
    async def create_token(request, user):
        d = await body(request)
        label = str(d.get("label") or "API token")[:100]
        raw = await accounts._t(repo.create_token, "personal", user["id"], 365 * 86400,
                                scopes=["stmtforge"], label=label, prefix="sft_")
        return {"token": raw, "label": label, "note": "Copy it now; it is not shown again."}

    @endpoint(write=True)
    async def revoke_token(request, user):
        tid = request.path_params["tid"]
        if not re.fullmatch(r"[0-9a-f]{16}", tid) or not await accounts._t(
                repo.revoke_token_by_id, user["id"], tid):
            raise ValueError("No such token.")
        return {"revoked": True}

    # ── billing (Razorpay subscriptions) ─────────────────────────────────────

    @endpoint(write=True)
    async def subscribe(request, user):
        if not settings.billing_enabled:
            raise ValueError("Payments are not enabled on this server yet.")
        async with httpx.AsyncClient(timeout=15, auth=(settings.razorpay_key_id,
                                                       settings.razorpay_key_secret)) as http:
            r = await http.post("https://api.razorpay.com/v1/subscriptions", json={
                "plan_id": settings.razorpay_plan_id, "total_count": 120, "customer_notify": 1,
                "notes": {"user_id": user["id"], "email": user["email"]}})
        if r.status_code >= 300:
            raise ValueError("Could not start checkout. Try again later.")
        sub = r.json()
        await accounts._t(repo.set_plan, user["id"], user["plan"], user.get("plan_expires_at"), sub["id"])
        return {"checkout_url": sub.get("short_url"), "subscription_id": sub["id"]}

    async def razorpay_webhook(request: Request):
        try:
            raw = await read_limited(request, 256 * 1024)
        except ValueError:
            return JSONResponse({"error": "too large"}, status_code=413)
        if not verify_razorpay_signature(raw, request.headers.get("x-razorpay-signature", ""),
                                         settings.razorpay_webhook_secret or ""):
            return JSONResponse({"error": "bad signature"}, status_code=400)
        event_id = request.headers.get("x-razorpay-event-id")
        # Only completed events are recorded, so a failure below makes Razorpay's
        # retry run the update again. Plan updates are idempotent, so a rare
        # concurrent double delivery is harmless.
        if event_id and await accounts._t(repo.webhook_processed, event_id):
            return JSONResponse({"result": "duplicate"})
        try:
            payload = json.loads(raw)
        except ValueError:
            return JSONResponse({"error": "bad json"}, status_code=400)
        sub = (((payload.get("payload") or {}).get("subscription") or {}).get("entity")) or {}
        uid = (sub.get("notes") or {}).get("user_id") or await accounts._t(
            repo.user_by_subscription, sub.get("id", ""))
        ev = payload.get("event", "")
        result = "ignored"
        if uid and ev in ("subscription.activated", "subscription.charged", "subscription.resumed"):
            # paid through current_end, plus 3 days' grace for the next charge
            expires = int(sub.get("current_end") or (now() + 31 * 86400)) + 3 * 86400
            await accounts._t(repo.set_plan, uid, "pro", expires, sub.get("id"))
            result = "pro"
        elif uid and ev in ("subscription.cancelled", "subscription.halted", "subscription.completed"):
            await accounts._t(repo.set_plan, uid, "free", None)
            result = "free"
        if event_id:
            await accounts._t(repo.webhook_seen, event_id)
        return JSONResponse({"result": result})

    R = Route
    return [
        R("/api/config", config), R("/api/cards", cards_catalog),
        R("/api/me", me), R("/api/me", delete_me, methods=["DELETE"]),
        R("/api/export.csv", export),
        R("/api/statements", statements), R("/api/statements", upload, methods=["POST"]),
        R("/api/statements/{sid}", delete_statement, methods=["DELETE"]),
        R("/api/transactions", transactions), R("/api/summary", summary),
        R("/api/insights", insights),
        R("/api/recommendations", recommendations, methods=["POST"]),
        R("/api/portfolio", portfolio, methods=["POST"]),
        R("/api/compare", compare, methods=["POST"]),
        R("/api/best-card", best_card),
        R("/api/my-cards", my_cards), R("/api/my-cards", set_my_cards, methods=["PUT"]),
        R("/api/gmail", gmail_status), R("/api/gmail", gmail_disconnect, methods=["DELETE"]),
        R("/api/gmail/sync", gmail_run, methods=["POST"]),
        R("/api/pdf-profile", pdf_profile), R("/api/pdf-profile", set_pdf_profile, methods=["PUT"]),
        R("/api/tokens", tokens), R("/api/tokens", create_token, methods=["POST"]),
        R("/api/tokens/{tid}", revoke_token, methods=["DELETE"]),
        R("/api/billing/subscribe", subscribe, methods=["POST"]),
        R("/webhooks/razorpay", razorpay_webhook, methods=["POST"]),
    ]
