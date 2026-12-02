# StmtForge security audit (2026-12-02)

**Scope:** the whole workflow, end to end:
- local CLI and MCP server
- cloud web app, REST API, PWA and Android TWA
- Claude connector (MCP + OAuth 2.1)
- data store, payments, CI/CD and deployment (Docker/Compose/Caddy, Vercel + Supabase, Apify)

**Method:** a manual review against OWASP ASVS 4.0.3 (L2) and the MCP authorization
spec, plus open-source scanners. The table below shows each tool, what it found, and
what was done about it.

| Stage | Tool | Result |
|---|---|---|
| SAST | Semgrep OSS rules (python, javascript, dockerfile, yaml, html, secrets) | 95 raw hits. Triaged: 0 exploitable. 21 supply-chain findings fixed (unpinned actions, root container); the rest were false positives, e.g. decorated MCP tools flagged as "useless inner functions", fixed-table-name SQL, argv subprocess calls. |
| SAST | Bandit | 6 low/medium hits, all expected (0.0.0.0 binds inside containers; URL constants flagged as passwords). |
| SCA | pip-audit (PyPI / OSV advisories) | 0 known vulnerabilities in both the cloud image set and the full package. |
| Secrets | detect-secrets, plus a grep of the full git history | 0 real secrets. Hits were the CI-only Postgres password, OAuth field names and config placeholders. |
| IaC | Checkov (Dockerfile, GitHub Actions) | Dockerfile 92/92 checks pass. 3 workflows lacked least-privilege `permissions`: fixed. |
| Review | Graphify PR review | 4 findings (1 P1, 3 P2): all fixed with regression tests. |
| CI (ongoing) | `.github/workflows/security.yml` | CodeQL (security-extended), Semgrep, pip-audit, gitleaks, Trivy, OWASP ZAP baseline (weekly / on demand), and Anthropic's claude-code-security-review on PRs when `ANTHROPIC_API_KEY` is set. |

## Findings and fixes

Severity follows CVSS-style judgement for this app's threat model. Users' financial
data is the asset; attackers are anonymous internet users, malicious OAuth clients,
or other tenants.

| # | Sev | Finding | Fix | Test |
|---|---|---|---|---|
| 1 | High | OAuth DCR accepted `http://localhost.attacker.com/...` (prefix check), so a malicious client could steal authorization codes. (Graphify P1) | `is_allowed_redirect_uri`: https; http only to real loopback hosts; RFC 8252 private-use schemes; no fragments, userinfo or script schemes. The consent page shows where the user will be sent. | `test_review_fixes.py` (13 cases) |
| 2 | High | On Supabase, tables in `public` are exposed through the Data API with the public anon key. | Tables live in a dedicated `stmtforge` schema owned by a non-superuser role (`stmtforge_app`, no BYPASSRLS). On Postgres, `init_db` also enables RLS on every table and revokes `anon`/`authenticated` grants. | `test_postgres_tables_have_rls` |
| 3 | High | A deployment without `STMTFORGE_ENV=prod` would silently use a publicly known dev key (session signing, CSRF, data encryption) and allow dev login. | Any non-localhost `STMTFORGE_BASE_URL` forces prod: keys are required and dev login is refused. | `test_settings_security.py` |
| 4 | Med | Grafana admin defaulted to `change-me` and was publicly routed. (Graphify P2) | Password required (`:?`), bound to 127.0.0.1, no public Caddy route. | `test_grafana_*` |
| 5 | Med | OAuth access tokens issued to MCP clients were also accepted by the REST API, including `DELETE /api/me`. | Bearer auth on the REST API accepts only personal tokens; OAuth tokens are scoped to `/mcp`. | e2e connector test |
| 6 | Med | Consent page CSP `form-action 'self' https:` blocked redirects to loopback and app-scheme clients (Claude Code, Cursor), and was broader than needed. | Per-request CSP: `form-action 'self' <exact client callback origin>`. Middleware no longer overrides a handler's CSP. | e2e header assertion |
| 7 | Med | Memory DoS: REST bodies were fully buffered before the size check; crafted many-page PDFs could pin a CPU. | Streaming `read_limited` (checks Content-Length first), PDF page cap (60), bounded parse concurrency. Vercel also caps bodies at 4.5 MB. | raw-socket test, `test_pdf_page_limit` |
| 8 | Med | Webhook events were marked processed before the plan update, so a failure lost the payment. (Graphify P2) | Mark processed only after success; updates are idempotent. | `test_webhook_retry_*` |
| 9 | Low | Open redirect: `next=/\evil.com` passed `_safe_next`. | Reject backslashes and control characters. | e2e |
| 10 | Low | CSV formula injection in the export (merchant descriptors starting with `=`). | Cells starting with `=+-@\t\r` are prefixed with `'`. | e2e |
| 11 | Low | Token revoke matched the id as a LIKE pattern (`%` wildcards; own tokens only). | id must match `[0-9a-f]{16}`. | e2e |
| 12 | Low | Logout via GET (cross-site logout). | POST + CSRF only. | e2e |
| 13 | Low | `/metrics` public when no token was set (Vercel has no Caddy in front). | 404 in prod unless `METRICS_TOKEN` is set; constant-time compare. | |
| 14 | Low | Duplicate concurrent uploads charged quota twice. (Graphify P2) | Quota is recorded only when the statement is actually stored. | `test_race_duplicate_upload_is_free` |
| 15 | Low | No HSTS outside Caddy. | App sends HSTS on https. | |
| 16 | Info | GitHub Actions on mutable tags; Apify image ran as root. | All actions pinned to commit SHAs; non-root user. | |
| 17 | Medium | Gmail import adds a long-lived Google refresh token and PDF password hints. | Read-only scope; both AES-GCM encrypted with per-user AAD; grant checked for the scope; revoked at Google on disconnect; auto-unlinked on `invalid_grant`; message ids kept only as HMACs; no email content stored. | `test_gmail_owner.py` |
| 18 | Medium | Gmail link CSRF: an attacker could try to attach their mailbox to a victim's session. | Signed state bound to the signed-in user id and the state cookie; link only if the callback's session user matches. | |
| 19 | Low | Owner plan by email could be claimed via dev login. | Owner requires a Google `sub`; `dev:` identities only count where dev login is allowed (never prod). | `test_owner_requires_real_google_identity` |
| 21 | Low | An undecryptable stored secret (data key rotated) returned 500 on every Import request. | Treated as not connected, so the user is asked to reconnect. | `gmail_link` / `pdf_profile` |
| 20 | Low | Client router called `loaders[hash]`, reaching `Object.prototype` members (`#constructor`). (Semgrep) | `Object.hasOwn` check. | |

## Controls verified (no change needed)

- **Auth:**
  - Google OIDC: state cookie, nonce, iss/aud/exp/email_verified checks.
  - Session tokens: 256-bit random, stored as SHA-256, HttpOnly + Secure + SameSite=Lax, revocable.
  - CSRF tokens are HMAC-bound to the session.
  - OAuth: PKCE S256 enforced, single-use 5-minute codes, rotating refresh tokens (reuse revokes the family), 1-hour access tokens.
- **Access control:** every query is filtered by the authenticated `user_id`; cross-tenant access is covered by e2e tests.
- **Data:**
  - PDFs and passwords are never persisted.
  - Descriptions are AES-256-GCM encrypted with the user id as AAD.
  - Duplicate files are detected with an HMAC fingerprint.
  - CSV export and full erasure are available.
  - Logs use the PII-redaction filter; Caddy drops Authorization and Cookie from its logs.
- **Browser:** strict CSP (no inline script or style), `frame-ancestors 'none'`, nosniff, Referrer-Policy, Permissions-Policy; DOM built with `textContent`, so there are no XSS sinks.
- **Payments:** Razorpay webhook HMAC is verified with constant-time compare; a missing secret means every webhook is rejected.
- **Infrastructure:** container is non-root with a read-only root filesystem and no-new-privileges; Postgres and Redis are not exposed; TLS everywhere; DB TLS (`sslmode=require`) for managed Postgres.

## Residual risks (accepted, monitor)

- **Prompt injection via transaction text.** Merchant descriptors reach the LLM
  through the MCP tools. Tools are read-mostly, `delete_statement` is annotated as
  destructive so clients ask the user first, and no tool reaches the network or other
  accounts.
- **Rate limiting on Vercel is per instance.** Add Upstash Redis (free tier,
  `REDIS_URL`) or enable Vercel Firewall rate-limit rules if abuse appears.
- **Quotas.** The check-then-record window allows a small overage under heavy
  concurrency.
- **ID-token signature.** Not re-verified; it's obtained over TLS straight from
  Google's token endpoint (OIDC Core 3.1.3.7).
- **Base images** are pinned by tag, not digest. Trivy in CI flags vulnerable bases.
- **Data key handling.** `STMTFORGE_DATA_KEY` lives in the platform's encrypted env.
  Losing it makes stored descriptions unreadable; leaking it requires DB access too.

## Re-running locally

```bash
pip install semgrep bandit pip-audit detect-secrets checkov
semgrep scan --config p/python --config p/owasp-top-ten --config p/secrets src
bandit -r src/stmtforge/cloud src/stmtforge/mcp
pip-audit -r deploy/requirements-cloud.txt
detect-secrets scan --all-files
checkov -d . --framework dockerfile github_actions
pytest -q                                   # 117 tests incl. security regressions
```
