"""Quotas, rate limiting, metrics and request middleware."""

from __future__ import annotations

import logging
import time
from collections import defaultdict, deque

import anyio
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Histogram, generate_latest

from stmtforge.cloud.repo import Repo
from stmtforge.cloud.settings import Settings
from stmtforge.mcp.billing import BILLABLE_EVENTS, BillingError

log = logging.getLogger("stmtforge.cloud")

REQUESTS = Counter("stmtforge_http_requests_total", "HTTP requests", ["route", "status"])
LATENCY = Histogram("stmtforge_http_request_seconds", "HTTP latency", ["route"],
                    buckets=(0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30))
EVENTS = Counter("stmtforge_billable_events_total", "Billable events", ["event", "plan"])
PARSE_SECONDS = Histogram("stmtforge_parse_seconds", "Statement parse time",
                          buckets=(0.25, 0.5, 1, 2, 4, 8, 16, 32))


class Quotas:
    """Per-user monthly quotas by plan."""

    def __init__(self, repo: Repo, settings: Settings):
        self.repo, self.s = repo, settings

    def limits(self, plan: str):
        return self.s.plans.get(plan) or self.s.plans["free"]

    async def check(self, user: dict, event: str) -> None:
        if event not in BILLABLE_EVENTS or user["plan"] == "owner":
            return
        used = (await anyio.to_thread.run_sync(self.repo.get_usage, user["id"])).get(event, 0)
        lim = self.limits(user["plan"])
        limit = lim.parses if event == "statement-parse" else lim.analyses
        if used >= limit:
            hint = (f" Upgrade to Pro (₹{self.s.plans['pro'].price_inr}/month) at "
                    f"{self.s.base_url}/app#account, or use the free local version: "
                    "pip install 'stmtforge[mcp]'.") if user["plan"] == "free" else ""
            raise BillingError(f"You've used this month's {limit} {event} quota on the "
                               f"{lim.name} plan.{hint}")

    async def record(self, user: dict, event: str) -> None:
        if event in BILLABLE_EVENTS:
            await anyio.to_thread.run_sync(self.repo.increment_usage, user["id"], event)
            EVENTS.labels(event, user["plan"]).inc()

    async def summary(self, user: dict) -> dict:
        used = await anyio.to_thread.run_sync(self.repo.get_usage, user["id"])
        lim = self.limits(user["plan"])
        return {"plan": lim.name, "price_inr": lim.price_inr,
                "plan_expires_at": user.get("plan_expires_at"),
                "usage": {"statement-parse": {"used": used.get("statement-parse", 0), "limit": lim.parses},
                          "analysis": {"used": used.get("analysis", 0), "limit": lim.analyses}}}


class RateLimiter:
    """Fixed-window limiter. Uses Redis when configured (shared across API
    replicas), otherwise process memory (single instance / dev)."""

    def __init__(self, redis_url: str | None):
        self._redis = None
        if redis_url:
            import redis.asyncio as aioredis
            self._redis = aioredis.from_url(redis_url, socket_timeout=0.5)
        self._mem: dict[str, deque] = defaultdict(deque)

    async def allow(self, key: str, limit: int, window: int) -> bool:
        if self._redis is not None:
            bucket = f"rl:{key}:{int(time.time() // window)}"
            try:
                pipe = self._redis.pipeline()
                pipe.incr(bucket)
                pipe.expire(bucket, window + 1)
                count, _ = await pipe.execute()
                return int(count) <= limit
            except Exception as exc:  # Redis down: fail open, keep serving
                log.warning("rate limiter redis error: %s", exc)
        now = time.monotonic()
        q = self._mem[key]
        while q and now - q[0] > window:
            q.popleft()
        if len(q) >= limit:
            return False
        q.append(now)
        return True


# Requests per minute per client IP, by path prefix (first match wins).
RATE_RULES = [
    ("/auth/", 30), ("/oauth/", 30), ("/register", 10), ("/token", 60),
    ("/api/statements", 20), ("/mcp", 120), ("/api/", 120),
]


def _route_label(path: str) -> str:
    for prefix in ("/mcp", "/api/statements", "/api/", "/auth/", "/oauth/", "/static/",
                   "/.well-known/", "/token", "/register", "/authorize"):
        if path.startswith(prefix):
            return prefix
    return "/other"


class EdgeMiddleware:
    """Security headers, rate limiting, metrics and access logs (no PII, no query strings)."""

    def __init__(self, app, limiter: RateLimiter, trust_proxy: bool = True, hsts: bool = False):
        self.app, self.limiter, self.trust_proxy, self.hsts = app, limiter, trust_proxy, hsts

    def _client_ip(self, scope) -> str:
        if self.trust_proxy:
            for k, v in scope.get("headers", []):
                if k == b"x-forwarded-for":
                    return v.decode().split(",")[0].strip()
        client = scope.get("client")
        return client[0] if client else "unknown"

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        path = scope["path"]
        route = _route_label(path)
        ip = self._client_ip(scope)
        for prefix, per_min in RATE_RULES:
            if path.startswith(prefix):
                if not await self.limiter.allow(f"{prefix}:{ip}", per_min, 60):
                    REQUESTS.labels(route, "429").inc()
                    await _send_json(send, 429, b'{"error":"rate limited, retry shortly"}',
                                     [(b"retry-after", b"60")])
                    return
                break
        start = time.perf_counter()
        status = {"code": 500}

        async def _send(message):
            if message["type"] == "http.response.start":
                status["code"] = message["status"]
                headers = list(message.get("headers", []))
                headers += [
                    (b"x-content-type-options", b"nosniff"),
                    (b"referrer-policy", b"strict-origin-when-cross-origin"),
                    (b"x-frame-options", b"DENY"),
                    (b"permissions-policy", b"camera=(), microphone=(), geolocation=()"),
                ]
                has_csp = any(k.lower() == b"content-security-policy" for k, _ in headers)
                if self.hsts:
                    headers.append((b"strict-transport-security", b"max-age=31536000; includeSubDomains"))
                if not path.startswith("/mcp") and not has_csp:
                    headers.append((b"content-security-policy",
                                    b"default-src 'self'; img-src 'self' data:; style-src 'self'; "
                                    b"script-src 'self'; connect-src 'self'; frame-ancestors 'none'; "
                                    b"form-action 'self' https:"))
                message["headers"] = headers
            await send(message)

        try:
            await self.app(scope, receive, _send)
        finally:
            elapsed = time.perf_counter() - start
            REQUESTS.labels(route, str(status["code"])).inc()
            LATENCY.labels(route).observe(elapsed)
            log.info("%s %s %s %.0fms", scope.get("method"), route, status["code"], elapsed * 1000)


async def _send_json(send, status: int, body: bytes, extra=()):
    await send({"type": "http.response.start", "status": status,
                "headers": [(b"content-type", b"application/json"), *extra]})
    await send({"type": "http.response.body", "body": body})


def metrics_payload() -> tuple[bytes, str]:
    return generate_latest(), CONTENT_TYPE_LATEST
