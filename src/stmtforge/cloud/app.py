"""ASGI application for StmtForge Cloud.

One stateless process serves everything, so it scales horizontally behind a
load balancer (state lives in Postgres; rate limits in Redis):

  /                 landing page            /app      the web app / PWA (Android TWA)
  /mcp              Claude connector (MCP, OAuth 2.1)
  /authorize /token /register /revoke /.well-known/oauth-*   OAuth (MCP SDK)
  /auth/*           Google sign-in          /oauth/consent  connector approval
  /api/*            REST API for web/Android
  /health /metrics  ops
"""

from __future__ import annotations

import logging
import os
import secrets
from contextlib import asynccontextmanager
from pathlib import Path

import anyio
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, Response
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from stmtforge.cloud.accounts import Accounts
from stmtforge.cloud.api import build_api_routes
from stmtforge.cloud.auth import WebAuth
from stmtforge.cloud.connector import build_connector
from stmtforge.cloud.db import get_engine, init_db
from stmtforge.cloud.gmail_sync import GmailSync
from stmtforge.cloud.ops import EdgeMiddleware, Quotas, RateLimiter, metrics_payload
from stmtforge.cloud.repo import Repo
from stmtforge.cloud.settings import Settings, get_settings

WEB_DIR = Path(__file__).parent / "web"
log = logging.getLogger("stmtforge.cloud")


def create_app(settings: Settings | None = None):
    s = settings or get_settings()
    engine = get_engine(s.database_url)
    init_db(engine)
    repo = Repo(engine, s.data_key, s.secret_key, s.owner_emails, allow_dev_owner=s.dev_login)
    quotas = Quotas(repo, s)
    accounts = Accounts(repo, quotas, s.parse_concurrency)
    web = WebAuth(repo, s)
    gmail = GmailSync(repo, accounts, s)
    connector = build_connector(repo, accounts, s, gmail)

    async def health(request: Request):
        try:
            await anyio.to_thread.run_sync(lambda: engine.connect().close())
            return JSONResponse({"status": "ok"})
        except Exception:
            return JSONResponse({"status": "db unavailable"}, status_code=503)

    async def metrics(request: Request):
        # Without a token, metrics are only served outside production.
        if s.metrics_token:
            if not secrets.compare_digest(request.headers.get("authorization", ""),
                                          f"Bearer {s.metrics_token}"):
                return JSONResponse({"error": "forbidden"}, status_code=403)
        elif os.getenv("STMTFORGE_ENV") == "prod":
            return JSONResponse({"error": "not found"}, status_code=404)
        body, ctype = metrics_payload()
        return Response(body, media_type=ctype)

    async def assetlinks(request: Request):
        # Lets the Android TWA open the site full-screen (Digital Asset Links).
        data = []
        if s.android_package and s.android_cert_sha256:
            data = [{"relation": ["delegate_permission/common.handle_all_urls"],
                     "target": {"namespace": "android_app", "package_name": s.android_package,
                                "sha256_cert_fingerprints": s.android_cert_sha256}}]
        return JSONResponse(data)

    def page(name: str, cache: str = "no-cache"):
        async def handler(request: Request):
            return FileResponse(WEB_DIR / name, headers={"cache-control": cache})
        return handler

    routes = [
        Route("/", page("index.html")),
        Route("/app", page("app.html")),
        Route("/connect", page("connect.html")),
        Route("/privacy", page("privacy.html")),
        Route("/manifest.webmanifest", page("manifest.webmanifest")),
        Route("/sw.js", page("sw.js")),
        Route("/health", health),
        Route("/metrics", metrics),
        Route("/.well-known/assetlinks.json", assetlinks),
        Route("/auth/google/start", web.google_start),
        Route("/auth/google/callback", web.google_callback),
        Route("/auth/gmail/start", web.gmail_start),
        Route("/auth/dev", web.dev_login),
        Route("/auth/logout", web.logout, methods=["POST"]),
        Route("/oauth/consent", web.consent, methods=["GET", "POST"]),
        *build_api_routes(repo, accounts, web, s, gmail),
        Mount("/static", StaticFiles(directory=WEB_DIR / "static"), name="static"),
    ]

    app = connector.streamable_http_app(
        streamable_http_path="/mcp",
        stateless_http=True,
        json_response=True,
        host="0.0.0.0",
        max_request_body_size=16 * 1024 * 1024,
    )
    app.router.routes.extend(routes)

    inner_lifespan = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(a):
        async def janitor():
            while True:
                try:
                    await anyio.to_thread.run_sync(repo.purge_expired)
                except Exception as exc:  # pragma: no cover
                    log.warning("purge failed: %s", exc)
                await anyio.sleep(3600)

        async with inner_lifespan(a) as state, anyio.create_task_group() as tg:
            tg.start_soon(janitor)
            yield state
            tg.cancel_scope.cancel()

    app.router.lifespan_context = lifespan
    app.state.repo = repo
    return EdgeMiddleware(app, RateLimiter(s.redis_url),
                          trust_proxy=os.getenv("TRUST_PROXY", "1") == "1",
                          hsts=s.secure_cookies)
