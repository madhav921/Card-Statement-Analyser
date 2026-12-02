"""Authentication.

* Browser / PWA / Android (TWA): Google sign-in → HttpOnly session cookie.
* Claude connector and other MCP clients: OAuth 2.1 with dynamic client
  registration and PKCE. The MCP SDK serves /authorize, /token, /register,
  /revoke and the metadata documents; this module supplies the provider. The
  user signs in with Google, approves the client on a consent page, and the
  client gets opaque, hashed-at-rest access + rotating refresh tokens.
* Scripts and clients without OAuth: personal API tokens (``sft_...``)
  created on the account page, sent as ``Authorization: Bearer``.
"""

from __future__ import annotations

import base64
import html
import json
import secrets
import time
from urllib.parse import urlencode, urlparse

import anyio
import httpx
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

from mcp.server.auth.provider import (
    AccessToken,
    AuthorizationCode,
    AuthorizationParams,
    AuthorizeError,
    RefreshToken,
    RegistrationError,
    TokenError,
    construct_redirect_uri,
)
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken

from stmtforge.cloud.repo import Repo
from stmtforge.cloud.security import Signer
from stmtforge.cloud.settings import Settings

SCOPE = "stmtforge"
SESSION_COOKIE = "sf_session"
GOOGLE_AUTH = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN = "https://oauth2.googleapis.com/token"
GMAIL_READONLY = "https://www.googleapis.com/auth/gmail.readonly"


def _run(fn, *a, **kw):
    return anyio.to_thread.run_sync(lambda: fn(*a, **kw))


# ── MCP OAuth provider ───────────────────────────────────────────────────────

class StmtForgeOAuthProvider:
    def __init__(self, repo: Repo, settings: Settings):
        self.repo, self.s = repo, settings

    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        info = await _run(self.repo.get_client, client_id)
        return OAuthClientInformationFull.model_validate(info) if info else None

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        uris = [str(u) for u in (client_info.redirect_uris or [])]
        if not uris:
            raise RegistrationError("invalid_redirect_uri", "at least one redirect_uri is required")
        for uri in uris:
            if not is_allowed_redirect_uri(uri):
                raise RegistrationError(
                    "invalid_redirect_uri",
                    "redirect_uris must be https, http on a loopback address, or a "
                    "private-use scheme (RFC 8252)")
        await _run(self.repo.save_client, client_info.client_id,
                   client_info.model_dump(mode="json", exclude_none=True))

    async def authorize(self, client: OAuthClientInformationFull, params: AuthorizationParams) -> str:
        rid = await _run(self.repo.save_oauth_request, client.client_id,
                         params.model_dump(mode="json"))
        return f"{self.s.base_url}/oauth/consent?{urlencode({'req': rid})}"

    async def load_authorization_code(self, client, authorization_code: str) -> AuthorizationCode | None:
        row = await _run(self.repo.get_code, authorization_code)
        if row is None or row["client_id"] != client.client_id:
            return None
        d = row["data"]
        return AuthorizationCode(code=authorization_code, scopes=d["scopes"],
                                 expires_at=row["expires_at"], client_id=row["client_id"],
                                 code_challenge=d["code_challenge"], redirect_uri=d["redirect_uri"],
                                 redirect_uri_provided_explicitly=d["redirect_uri_provided_explicitly"],
                                 resource=d.get("resource"), subject=row["user_id"])

    async def _issue(self, client_id: str, user_id: str, scopes: list[str],
                     resource: str | None) -> OAuthToken:
        family = secrets.token_hex(12)
        access = await _run(self.repo.create_token, "access", user_id, self.s.access_token_ttl,
                            client_id=client_id, scopes=scopes, resource=resource, family=family,
                            prefix="sfa_")
        refresh = await _run(self.repo.create_token, "refresh", user_id, self.s.refresh_token_ttl,
                             client_id=client_id, scopes=scopes, resource=resource, family=family,
                             prefix="sfr_")
        return OAuthToken(access_token=access, token_type="Bearer",
                          expires_in=self.s.access_token_ttl, scope=" ".join(scopes),
                          refresh_token=refresh)

    async def exchange_authorization_code(self, client, authorization_code: AuthorizationCode) -> OAuthToken:
        if not await _run(self.repo.consume_code, authorization_code.code):
            raise TokenError("invalid_grant", "authorization code already used")
        return await self._issue(client.client_id, authorization_code.subject,
                                 authorization_code.scopes, authorization_code.resource)

    async def load_refresh_token(self, client, refresh_token: str) -> RefreshToken | None:
        row = await _run(self.repo.get_token, refresh_token, ("refresh",))
        if row is None or row["client_id"] != client.client_id:
            return None
        return RefreshToken(token=refresh_token, client_id=row["client_id"],
                            scopes=row["scopes"].split(), expires_at=row["expires_at"],
                            resource=row["resource"], subject=row["user_id"])

    async def exchange_refresh_token(self, client, refresh_token: RefreshToken, scopes: list[str]) -> OAuthToken:
        row = await _run(self.repo.get_token, refresh_token.token, ("refresh",))
        if row is None:
            raise TokenError("invalid_grant", "refresh token revoked")
        await _run(self.repo.revoke_family, row["family"])  # rotation
        return await self._issue(client.client_id, row["user_id"],
                                 scopes or refresh_token.scopes, refresh_token.resource)

    async def load_access_token(self, token: str) -> AccessToken | None:
        row = await _run(self.repo.get_token, token, ("access", "personal"))
        if row is None:
            return None
        return AccessToken(token=token, client_id=row["client_id"] or "personal",
                           scopes=(row["scopes"] or SCOPE).split(), expires_at=row["expires_at"],
                           resource=row["resource"], subject=row["user_id"],
                           claims={"iss": self.s.base_url})

    async def revoke_token(self, token) -> None:
        row = await _run(self.repo.get_token, token.token, ("access", "refresh"))
        if row and row["family"]:
            await _run(self.repo.revoke_family, row["family"])

    async def exchange_identity_assertion(self, client, params) -> OAuthToken:
        raise TokenError("unsupported_grant_type", "not supported")


# ── Browser sessions ─────────────────────────────────────────────────────────

class WebAuth:
    def __init__(self, repo: Repo, settings: Settings):
        self.repo, self.s = repo, settings
        self.signer = Signer(settings.secret_key)

    # session helpers
    async def user_from_request(self, request: Request) -> dict | None:
        raw = request.cookies.get(SESSION_COOKIE)
        if raw:
            row = await _run(self.repo.get_token, raw, ("web",))
            if row:
                return await _run(self.repo.get_user, row["user_id"])
        auth = request.headers.get("authorization", "")
        if auth.lower().startswith("bearer "):
            # OAuth access tokens are scoped to /mcp; only personal tokens work here.
            row = await _run(self.repo.get_token, auth[7:].strip(), ("personal",))
            if row:
                return await _run(self.repo.get_user, row["user_id"])
        return None

    def csrf_ok(self, request: Request) -> bool:
        """Cookie-authenticated writes need X-CSRF-Token (bearer callers are exempt)."""
        if request.headers.get("authorization", "").lower().startswith("bearer "):
            return True
        raw = request.cookies.get(SESSION_COOKIE, "")
        return bool(raw) and secrets.compare_digest(
            request.headers.get("x-csrf-token", ""), self.signer.csrf_for(raw))

    def _set_session(self, resp: Response, raw: str) -> None:
        resp.set_cookie(SESSION_COOKIE, raw, max_age=self.s.session_ttl, httponly=True,
                        secure=self.s.secure_cookies, samesite="lax", path="/")

    async def _login(self, user: dict, next_url: str) -> Response:
        raw = await _run(self.repo.create_token, "web", user["id"], self.s.session_ttl, prefix="sfs_")
        resp = RedirectResponse(_safe_next(next_url), status_code=303)
        self._set_session(resp, raw)
        return resp

    # routes
    async def google_start(self, request: Request) -> Response:
        if not self.s.google_enabled:
            return JSONResponse({"error": "Google sign-in is not configured"}, status_code=503)
        nonce = secrets.token_urlsafe(16)
        state = self.signer.sign({"n": nonce, "next": _safe_next(request.query_params.get("next"))}, 600)
        params = {
            "client_id": self.s.google_client_id, "response_type": "code",
            "redirect_uri": f"{self.s.base_url}/auth/google/callback",
            "scope": "openid email profile", "state": state, "nonce": nonce,
            "prompt": "select_account",
        }
        resp = RedirectResponse(f"{GOOGLE_AUTH}?{urlencode(params)}", status_code=303)
        resp.set_cookie("sf_oauth_state", state, max_age=600, httponly=True,
                        secure=self.s.secure_cookies, samesite="lax", path="/auth")
        return resp

    async def gmail_start(self, request: Request) -> Response:
        """Ask Google for read-only Gmail access (offline) for the signed-in user."""
        if not self.s.google_enabled:
            return JSONResponse({"error": "Google is not configured"}, status_code=503)
        user = await self.user_from_request(request)
        if user is None:
            return RedirectResponse("/auth/google/start?" + urlencode({"next": "/auth/gmail/start"}),
                                    status_code=303)
        nonce = secrets.token_urlsafe(16)
        state = self.signer.sign({"n": nonce, "next": "/app#import", "purpose": "gmail",
                                  "uid": user["id"]}, 600)
        params = {
            "client_id": self.s.google_client_id, "response_type": "code",
            "redirect_uri": f"{self.s.base_url}/auth/google/callback",
            "scope": f"openid email {GMAIL_READONLY}", "state": state, "nonce": nonce,
            "access_type": "offline", "prompt": "consent", "include_granted_scopes": "false",
            "login_hint": user["email"],
        }
        resp = RedirectResponse(f"{GOOGLE_AUTH}?{urlencode(params)}", status_code=303)
        resp.set_cookie("sf_oauth_state", state, max_age=600, httponly=True,
                        secure=self.s.secure_cookies, samesite="lax", path="/auth")
        return resp

    async def _gmail_linked(self, request: Request, data: dict, token: dict, claims: dict) -> Response:
        user = await self.user_from_request(request)
        if user is None or user["id"] != data.get("uid"):
            return _page("Gmail not connected", "Sign in to StmtForge first, then connect Gmail.", 400)
        if GMAIL_READONLY not in str(token.get("scope", "")).split():
            return _page("Gmail not connected",
                         "Read access to Gmail was not granted. Tick the Gmail permission and try again.", 400)
        if not token.get("refresh_token"):
            return _page("Gmail not connected", "Google did not return offline access. Please try again.", 400)
        await _run(self.repo.set_gmail_link, user["id"], claims["email"], token["refresh_token"])
        resp = RedirectResponse("/app#import", status_code=303)
        resp.delete_cookie("sf_oauth_state", path="/auth")
        return resp

    async def google_callback(self, request: Request) -> Response:
        state = request.query_params.get("state", "")
        data = self.signer.unsign(state)
        if not data or state != request.cookies.get("sf_oauth_state"):
            return _page("Sign-in failed", "The sign-in link expired. Please try again.", 400)
        code = request.query_params.get("code")
        if not code:
            return _page("Sign-in cancelled", "You can close this window.", 400)
        async with httpx.AsyncClient(timeout=10) as http:
            r = await http.post(GOOGLE_TOKEN, data={
                "code": code, "client_id": self.s.google_client_id,
                "client_secret": self.s.google_client_secret,
                "redirect_uri": f"{self.s.base_url}/auth/google/callback",
                "grant_type": "authorization_code"})
        if r.status_code != 200:
            return _page("Sign-in failed", "Google did not accept the sign-in.", 400)
        # The ID token came straight from Google's token endpoint over TLS, so
        # per OIDC Core 3.1.3.7 its signature need not be re-verified here.
        claims = _jwt_claims(r.json().get("id_token", ""))
        if (claims.get("aud") != self.s.google_client_id
                or claims.get("iss") not in ("https://accounts.google.com", "accounts.google.com")
                or claims.get("nonce") != data["n"] or not claims.get("email_verified")
                or claims.get("exp", 0) < time.time()):
            return _page("Sign-in failed", "Could not verify your Google account.", 400)
        if data.get("purpose") == "gmail":
            return await self._gmail_linked(request, data, r.json(), claims)
        user = await _run(self.repo.upsert_google_user, claims["sub"], claims["email"],
                          claims.get("name"))
        resp = await self._login(user, data["next"])
        resp.delete_cookie("sf_oauth_state", path="/auth")
        return resp

    async def dev_login(self, request: Request) -> Response:
        """Local development / CI only (STMTFORGE_DEV_LOGIN=1, refused in prod)."""
        if not self.s.dev_login:
            return JSONResponse({"error": "not found"}, status_code=404)
        email = request.query_params.get("email", "dev@example.com")
        user = await _run(self.repo.upsert_google_user, "dev:" + email, email, email.split("@")[0])
        return await self._login(user, request.query_params.get("next", "/app"))

    async def logout(self, request: Request) -> Response:
        if request.method != "POST" or not self.csrf_ok(request):
            return JSONResponse({"error": "use POST with X-CSRF-Token"}, status_code=405)
        raw = request.cookies.get(SESSION_COOKIE)
        if raw:
            await _run(self.repo.delete_token, raw)
        resp = RedirectResponse("/", status_code=303)
        resp.delete_cookie(SESSION_COOKIE, path="/")
        return resp

    # OAuth consent for MCP clients (Claude etc.)
    async def consent(self, request: Request) -> Response:
        rid = request.query_params.get("req") or (await request.form()).get("req", "")
        req = await _run(self.repo.get_oauth_request, str(rid))
        if req is None:
            return _page("Link expired", "Start the connection again from your AI app.", 400)
        user = await self.user_from_request(request)
        if user is None:
            target = f"/oauth/consent?{urlencode({'req': rid})}"
            login = "/auth/google/start" if self.s.google_enabled else "/auth/dev"
            return RedirectResponse(f"{login}?{urlencode({'next': target})}", status_code=303)
        client = await _run(self.repo.get_client, req["client_id"]) or {}
        params = req["params"]
        session = request.cookies.get(SESSION_COOKIE, "")
        if request.method == "GET":
            redirect_src = _csp_source(params["redirect_uri"])
            name = html.escape(client.get("client_name") or "An AI application")
            target = html.escape(urlparse(params["redirect_uri"]).netloc
                                 or urlparse(params["redirect_uri"]).scheme)
            resp = _page(
                "Connect to StmtForge",
                f"<p><b>{name}</b> wants to access your StmtForge account "
                f"({html.escape(user['email'])}): read your parsed statements and spend "
                "insights, upload statements and run card recommendations.</p>"
                f"<p class='small muted'>After you approve, you'll return to <b>{target}</b>. "
                "Only continue if you started this from that app.</p>"
                "<p>You can disconnect it any time from App → Connect.</p>"
                f"<form method='post'><input type='hidden' name='req' value='{html.escape(rid)}'>"
                f"<input type='hidden' name='csrf' value='{self.signer.csrf_for(session)}'>"
                "<button name='decision' value='allow' class='btn primary'>Allow</button> "
                "<button name='decision' value='deny' class='btn'>Deny</button></form>",
                raw=True)
            resp.headers["content-security-policy"] = (
                "default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; "
                f"frame-ancestors 'none'; form-action 'self' {redirect_src}")
            return resp
        form = await request.form()
        if not secrets.compare_digest(str(form.get("csrf", "")), self.signer.csrf_for(session)):
            return _page("Request blocked", "Security check failed; try again.", 400)
        await _run(self.repo.delete_oauth_request, rid)
        redirect = params["redirect_uri"]
        if form.get("decision") != "allow":
            return RedirectResponse(construct_redirect_uri(
                redirect, error="access_denied", state=params.get("state")), status_code=303)
        code = secrets.token_urlsafe(32)
        await _run(self.repo.save_code, code, req["client_id"], user["id"], {
            "scopes": params.get("scopes") or [SCOPE],
            "code_challenge": params["code_challenge"], "redirect_uri": redirect,
            "redirect_uri_provided_explicitly": params["redirect_uri_provided_explicitly"],
            "resource": params.get("resource")})
        return RedirectResponse(construct_redirect_uri(redirect, code=code, state=params.get("state")),
                                status_code=303)


def _csp_source(uri: str) -> str:
    """CSP source expression for an (already validated) redirect URI."""
    u = urlparse(uri)
    if u.scheme in ("http", "https"):
        return f"{u.scheme}://{u.netloc}"
    return f"{u.scheme}:"


_LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1", "[::1]"}
_FORBIDDEN_SCHEMES = {"javascript", "data", "file", "vbscript", "about", "blob", "http", "https"}


def is_allowed_redirect_uri(uri: str) -> bool:
    """OAuth 2.1 / RFC 8252 redirect rules.

    * https to any host (web clients such as claude.ai),
    * http only to an actual loopback host (native/CLI clients),
    * private-use schemes like ``com.example.app:/cb`` (must contain a dot),
    never fragments, userinfo, or script-capable schemes.
    """
    try:
        u = urlparse(uri)
        host = (u.hostname or "").lower()
    except ValueError:
        return False
    if u.fragment or "@" in (u.netloc or ""):
        return False
    scheme = (u.scheme or "").lower()
    if scheme == "https":
        return bool(host)
    if scheme == "http":
        return host in _LOOPBACK_HOSTS
    return bool(scheme) and "." in scheme and scheme not in _FORBIDDEN_SCHEMES


def _safe_next(url: str | None) -> str:
    """Same-origin relative paths only (blocks //host, /\\host and control chars)."""
    if (not url or not url.startswith("/") or url.startswith("//") or "\\" in url
            or any(ord(ch) < 32 for ch in url)):
        return "/app"
    return url


def _jwt_claims(token: str) -> dict:
    try:
        payload = token.split(".")[1]
        return json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    except Exception:
        return {}


def _page(title: str, body: str, status: int = 200, raw: bool = False) -> HTMLResponse:
    content = body if raw else f"<p>{html.escape(body)}</p>"
    return HTMLResponse(
        "<!doctype html><html lang='en'><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width,initial-scale=1'>"
        f"<title>{html.escape(title)} · StmtForge</title><link rel='stylesheet' href='/static/app.css'>"
        f"</head><body class='narrow'><main class='card'><h1>{html.escape(title)}</h1>{content}"
        "</main></body></html>", status_code=status)
