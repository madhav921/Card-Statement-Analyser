"""The web page behind the ``stmtforge`` command, reachable only from this computer.

It has no accounts, cookies, database or log of requests. A PDF is parsed in a
temp file that is deleted before the answer is sent. The results live in the
browser tab, which sends the transactions back when it needs an analysis, so
closing the tab is all it takes to forget them.
"""

from __future__ import annotations

import base64
import binascii
import json
import logging
from pathlib import Path
from urllib.parse import urlsplit

import anyio
import anyio.to_thread
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, Response
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from stmtforge.mcp import service

HERE = Path(__file__).parent
MAX_TRANSACTIONS = 5000
MAX_JSON = 2 * 1024 * 1024            # an analysis request: transactions as JSON

log = logging.getLogger("stmtforge.web")


class _TooLarge(ValueError):
    pass


async def _json_body(request: Request, limit: int) -> dict:
    # A JSON content type cannot be sent across sites without a CORS preflight,
    # which this server never answers.
    if request.headers.get("content-type", "").split(";")[0].strip() != "application/json":
        raise ValueError("Send JSON.")
    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > limit:
        raise _TooLarge("That is too large.")
    chunks, size = [], 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > limit:
            raise _TooLarge("That is too large.")
        chunks.append(chunk)
    try:
        data = json.loads(b"".join(chunks))
    except ValueError:
        raise ValueError("Send JSON.") from None
    if not isinstance(data, dict):
        raise ValueError("Send a JSON object.")
    return data


def _number(value, name: str, lo: float, hi: float) -> float | None:
    if value in (None, ""):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{name} must be a number.") from None
    if not lo <= number <= hi:
        raise ValueError(f"{name} must be between {lo:g} and {hi:g}.")
    return number


def _parse(data: dict) -> dict:
    try:
        pdf = base64.b64decode(str(data.get("pdf_base64", "")).split(",")[-1], validate=True)
    except (binascii.Error, ValueError):
        raise ValueError("The file did not arrive in one piece. Try again.") from None
    result = service.parse_statement_bytes(
        pdf, [str(data.get("password") or "")[:128]], str(data.get("bank") or "")[:20] or None)
    if not result["transactions"]:
        raise ValueError("No credit card transactions found in this PDF. " + " ".join(result["warnings"]))
    return {k: result[k] for k in ("bank", "bank_name", "beta", "transactions", "reconciliation", "warnings")}


def _analyse(data: dict) -> dict:
    txns = data.get("transactions")
    if not isinstance(txns, list) or not txns:
        raise ValueError("Upload a statement first.")
    if len(txns) > MAX_TRANSACTIONS:
        raise ValueError(f"At most {MAX_TRANSACTIONS} transactions at a time.")
    txns = service.normalize_transactions(txns)
    max_fee = _number(data.get("max_fee"), "Maximum fee", 0, 1_000_000)
    n_cards = int(_number(data.get("n_cards"), "Number of cards", 1, 4) or 2)
    goal = str(data.get("goal") or "")[:20] or None
    out = {"summary": service.summarize_spend(txns), "insights": service.spend_insights(txns),
           "ranking": None, "combination": None, "ranking_note": None}
    try:
        out["ranking"] = service.recommend_cards(
            txns, max_annual_fee=None if max_fee is None else int(max_fee), goal=goal, top_n=6)
        out["combination"] = service.optimize_portfolio(
            txns, n_cards=n_cards, max_annual_fee_per_card=None if max_fee is None else int(max_fee))
    except service.StmtForgeError as exc:
        out["ranking_note"] = str(exc)
    return out


def _best_card(data: dict) -> dict:
    cards = data.get("my_cards") or []
    if not isinstance(cards, list) or len(cards) > 40:
        raise ValueError("Pick up to 40 cards.")
    return service.best_card_for_purchase(
        str(data.get("merchant") or "")[:200], _number(data.get("amount"), "Amount", 0, 1e9),
        None, [str(c)[:64] for c in cards])


class Guard:
    """Request checks and security headers around the whole app."""

    extra_headers: dict[str, str] = {}

    def __init__(self, app):
        self.app = app

    def allowed_host(self, name: str | None) -> bool:
        # Stops another website from reaching this server by pointing its own
        # domain at 127.0.0.1 (DNS rebinding).
        return name in ("127.0.0.1", "localhost", "::1")

    def refusal(self, scope, headers: dict) -> tuple[int, str] | None:
        host = headers.get("host", "")
        try:
            name = urlsplit("//" + host).hostname
        except ValueError:
            name = None
        if not self.allowed_host(name):
            return 403, "Open this page at http://127.0.0.1"
        origin = headers.get("origin")
        if scope["method"] not in ("GET", "HEAD") and origin and urlsplit(origin).netloc != host:
            return 403, "Requests from other sites are not accepted."
        return None

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)

        async def secured(message):
            if message["type"] == "http.response.start":
                extra = {
                    "content-security-policy":
                        "default-src 'none'; script-src 'self'; style-src 'self'; font-src 'self'; "
                        "img-src 'self' data:; connect-src 'self'; base-uri 'none'; "
                        "form-action 'none'; frame-ancestors 'none'",
                    "x-content-type-options": "nosniff", "x-frame-options": "DENY",
                    "referrer-policy": "no-referrer", "cross-origin-opener-policy": "same-origin",
                    "cross-origin-resource-policy": "same-origin",
                    "permissions-policy": "camera=(), microphone=(), geolocation=()",
                }
                if scope["path"].startswith("/api/"):
                    extra["cache-control"] = "no-store"
                extra |= self.extra_headers
                message["headers"] = [*message.get("headers", []),
                                      *((k.encode(), v.encode()) for k, v in extra.items())]
            await send(message)

        headers = {k.decode("latin-1"): v.decode("latin-1") for k, v in scope["headers"]}
        refusal = self.refusal(scope, headers)
        if refusal:
            return await JSONResponse({"error": refusal[1]}, refusal[0])(scope, receive, secured)
        await self.app(scope, receive, secured)


def create_app(guard: type[Guard] = Guard, extra_routes=(), hosted: bool = False):
    slots = anyio.CapacityLimiter(2)

    def endpoint(work, limit: int):
        async def handler(request: Request) -> Response:
            try:
                data = await _json_body(request, limit)
                result = await anyio.to_thread.run_sync(work, data, limiter=slots)
                return JSONResponse(json.loads(json.dumps(result, default=str)))
            except _TooLarge as exc:
                return JSONResponse({"error": str(exc)}, 413)
            except (service.StmtForgeError, ValueError) as exc:
                return JSONResponse({"error": str(exc)}, 400)
            except Exception as exc:
                # The message could quote a statement, so only the type is logged.
                log.error("%s failed: %s", request.url.path, type(exc).__name__)
                return JSONResponse({"error": "Something went wrong while reading that."}, 500)
        return handler

    async def info(request: Request) -> Response:
        return JSONResponse({
            "hosted": hosted, "max_upload_mb": service.MAX_UPLOAD_PDF_BYTES // (1024 * 1024),
            "banks": service.supported_banks(),
            "cards": [{"id": c["card_id"], "name": c["name"]} for c in service.list_cards()]})

    async def home(request: Request) -> Response:
        return FileResponse(HERE / "index.html", headers={"cache-control": "no-cache"})

    async def health(request: Request) -> Response:
        return JSONResponse({"status": "ok"})

    routes = [
        Route("/", home), Route("/health", health), Route("/api/info", info),
        Route("/api/parse", endpoint(_parse, service.MAX_UPLOAD_PDF_BYTES * 4 // 3 + 4096), methods=["POST"]),
        Route("/api/analyse", endpoint(_analyse, MAX_JSON), methods=["POST"]),
        Route("/api/best-card", endpoint(_best_card, 16 * 1024), methods=["POST"]),
        Mount("/static", StaticFiles(directory=HERE / "static")),
    ]
    return guard(Starlette(routes=[*routes, *extra_routes]))
