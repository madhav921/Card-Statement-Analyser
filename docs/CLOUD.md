# StmtForge Cloud: architecture and operations

StmtForge ships in three forms that share one parsing and recommendation core:

| Form | Who it's for | Where data lives | Price |
|---|---|---|---|
| **Local**: CLI, Streamlit dashboard, `stmtforge mcp` | Developers, privacy maximalists | User's machine only | Free (MIT) |
| **Cloud**: website, Android app, Claude connector | Everyone else | Your server, per user, encrypted | Free tier + Pro |
| **Apify Actor**: stateless MCP | Developers on the Apify marketplace | Nowhere (in-memory) | Pay per event |

## System design

```
 Browser / PWA ─┐                       ┌───────────── api (stateless, N replicas) ─────────────┐
 Android (TWA) ─┼─ HTTPS ─▶ Caddy ─────▶│ Starlette app                                         │
 Claude / MCP  ─┘   (TLS, HTTP/3,        │  /            website (static)                       │
                    compression,         │  /app         PWA                                    │
                    least_conn LB,       │  /api/*       REST (cookie session + CSRF, or Bearer) │
                    health checks)       │  /mcp         MCP Streamable HTTP (OAuth 2.1 Bearer)  │
                                         │  /authorize /token /register /revoke  (MCP SDK OAuth) │
                                         │  /auth/google/*  Google OIDC sign-in                  │
                                         │  EdgeMiddleware: rate limit · security headers ·      │
                                         │                  Prometheus metrics · JSON logs        │
                                         └──────┬───────────────────────────┬────────────────────┘
                                                │                           │
                                         PostgreSQL 17                 Redis 7
                                    users, tokens (hashed),     shared fixed-window
                                    statements, transactions    rate-limit counters
                                    (AES-GCM descriptions),     (fails open if down)
                                    usage, OAuth clients/codes
                                                │
                                      nightly pg_dump (14 days)
```

**Stateless API.** No in-process session state: MCP runs in stateless HTTP mode,
sessions and tokens live in Postgres, and rate limits in Redis. Any replica can serve
any request, so `docker compose up -d --scale api=3` scales out and Caddy balances by
least connections.

**CPU-bound parsing** runs in worker threads behind a per-process limiter
(`PARSE_CONCURRENCY`), so a burst of uploads queues instead of starving the event
loop. Measured on a small sandbox with 2 workers and 40 concurrent users (240
requests): 0 errors, reads p50 361 ms, recommendations p50 561 ms, PDF parses p50
about 3 s (queueing). Add replicas to raise parse throughput.

**Identity.** One user model behind three front doors:

| Client | How it authenticates |
|---|---|
| Website, PWA, Android TWA | Google sign-in → `sf_session` cookie (HttpOnly, Secure, SameSite=Lax), stored hashed and revocable. State-changing calls also need an `X-CSRF-Token` derived from the session. |
| Claude connector, other MCP clients | OAuth 2.1 authorization code + PKCE with dynamic client registration (MCP auth spec). `/authorize` → Google sign-in → consent page → code → access token (1 h) + rotating refresh token (30 d). Tokens are opaque and stored as SHA-256 hashes. |
| Scripts, MCP clients without OAuth | Personal API tokens (`sft_…`), created and revoked in App → Connect. |

**Data protection.**
- PDFs and passwords are never written to storage. They're parsed in a private temp
  dir that is deleted before the response is sent.
- Transaction descriptions are encrypted with AES-256-GCM (`STMTFORGE_DATA_KEY`); the
  user id is bound as associated data, so a row copied to another user doesn't decrypt.
- Duplicate uploads are detected with an HMAC fingerprint, not a raw file hash.
- Users can export (CSV) and erase everything, matching DPDP Act access and erasure.
- Logs carry route, status and latency only, through the package's PII redaction
  filter. Caddy strips Authorization, Cookie and Set-Cookie from access logs.
- CSP `default-src 'self'` with no inline scripts, HSTS, `nosniff`,
  `frame-ancestors 'none'`. The container runs as non-root with a read-only root
  filesystem and `no-new-privileges`.

**Plans and billing.** Quotas are per user per calendar month (`usage` table). Only
`statement-parse` and `analysis` events count; re-uploading the same file is free.
Pro uses Razorpay Subscriptions: `/api/billing/subscribe` creates a subscription with
`notes.user_id`, and the signed webhook `/webhooks/razorpay` (HMAC-verified,
idempotent by event id) upgrades or downgrades the user. Pro lasts until
`current_end` plus 3 days' grace.

## Open-source components

| Need | Component | Why |
|---|---|---|
| TLS, reverse proxy, LB | Caddy 2 | Automatic Let's Encrypt, HTTP/3, one small binary |
| Database | PostgreSQL 17 | Durable, simple ops; SQLite for dev/tests |
| Shared rate limits | Redis 7 (no persistence) | Fast counters shared across replicas |
| App server | Uvicorn + Starlette | Already required by the MCP SDK, so no extra framework |
| MCP + OAuth server | Official `mcp` Python SDK | Spec-compliant discovery, DCR, PKCE, token endpoints |
| Data access | SQLAlchemy Core | Same code on Postgres and SQLite |
| Crypto | `cryptography` (AES-GCM) | Audited primitives |
| Metrics | `prometheus-client`, Prometheus, Grafana (`--profile monitoring`) | Request rate, latency, billable events, parse time |
| Backups | `pg_dump` sidecar | Daily, 14-day retention in `deploy/backups/` |
| Android | Bubblewrap TWA | ~1 MB APK, no second codebase |
| CI/CD | GitHub Actions + GHCR | Tests on Postgres/Redis, image build, APK build |

The cloud image installs no Streamlit or Plotly; `deploy/requirements-cloud.txt`
holds only what the server needs.

## Free deployment: Vercel + Supabase

This runs at $0: Vercel Hobby for the app (Mumbai `bom1`, HTTPS on
`*.vercel.app`) and Supabase Free for Postgres (Mumbai `ap-south-1`).

| Piece | Setting |
|---|---|
| Vercel project | `stmtforge`, Root Directory `deploy/vercel` (see `deploy/vercel/`: `build.sh` bundles the server code + card rules, `index.py` exposes `app`) |
| Database | Supabase project `stmtforge`; role `stmtforge_app` (non-superuser, no BYPASSRLS) owning schema `stmtforge`, which the Supabase Data API doesn't expose |
| `DATABASE_URL` | Transaction pooler, from Supabase → Connect → Transaction pooler: `postgresql://stmtforge_app.<project-ref>:<password>@<pooler-host>:6543/postgres` |
| Secrets (Vercel, type Sensitive) | `STMTFORGE_SECRET_KEY`, `STMTFORGE_DATA_KEY`, `METRICS_TOKEN`, `DATABASE_URL`, `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET` |
| Plain env | `OWNER_EMAILS`, `STMTFORGE_BASE_URL=https://stmtforge.vercel.app`, `STMTFORGE_ENV=prod`, `TRUST_PROXY=1`, `PARSE_CONCURRENCY=2` |

Limits on the free tiers:
- Vercel request bodies max out at 4.5 MB, so browser uploads are capped at
  3 MB (`STMTFORGE_MAX_UPLOAD_PDF_BYTES`). Gmail fetches happen server-side and
  keep the full 10 MB parser limit (`STMTFORGE_MAX_PDF_BYTES`).
- Rate limits are per function instance; add Upstash Redis as `REDIS_URL` for global limits.
- Supabase Free pauses after a week without activity; any request wakes it.

## Gmail import

`/auth/gmail/start` asks Google for `gmail.readonly` with offline access and
returns through the same `/auth/google/callback` (no extra redirect URI). The
refresh token and the user's PDF password hints are stored AES-GCM encrypted in
`user_secrets`. `POST /api/gmail/sync` reuses the local fetcher's rules
(`stmtforge.gmail.rules.GmailRules`). The Gmail query is the local one verbatim
— `after: has:attachment filename:pdf (keywords)` — with senders filtered after
the search rather than inside it, so an email from a bank that isn't on the list
is reported with a reason instead of vanishing. The response carries `found`
(messages matching), per-status counts and one logged line per message, so the
UI can show "N of M scanned" and why anything was skipped. PDFs are parsed in
memory in 35-second batches; the client repeats the call while `remaining > 0`.
`months` overrides the window (default: 24 months on a first run, incremental
after that, 48 months for a full rescan). Processed messages are recorded
only as HMACs in `gmail_seen`. Claude can run the same import through the
`sync_gmail_statements` tool.

Google setup: enable the Gmail API in the Cloud project, and add the
`gmail.readonly` scope on Google Auth Platform → Data Access. While the app is
in Testing, only listed test users can connect Gmail. `gmail.readonly` is a
restricted scope, so opening Gmail import to the public requires Google's
verification and a CASA security assessment.

## Owner account

`OWNER_EMAILS` (comma-separated) gives those Google-verified accounts the
`owner` plan: every feature and no quotas. Dev logins never count as the owner
in production.

## Deploy (VPS)

```bash
# on a fresh Ubuntu VPS with DNS for your domain pointing at it
curl -fsSL https://raw.githubusercontent.com/madhav921/Card-Statement-Analyser/main/deploy/deploy.sh \
  | sudo bash -s -- stmtforge.example.com you@example.com
```

The script installs Docker, opens ports 22/80/443, clones the repo to
`/opt/stmtforge`, generates secrets into `deploy/.env` (mode 600), builds and starts
the stack, and waits for `https://DOMAIN/health`. Then:

1. **Google sign-in.** In Google Cloud Console → Credentials → OAuth client (Web), add
   the redirect URI `https://DOMAIN/auth/google/callback`. Put the ID and secret in
   `deploy/.env`, then run `docker compose up -d`.
2. **Back up `STMTFORGE_DATA_KEY`** somewhere safe. Without it, stored descriptions
   can't be read.
3. **Payments (optional).** Create a Razorpay plan (₹199/month), set the `RAZORPAY_*`
   values, and add a webhook to `https://DOMAIN/webhooks/razorpay` for the
   `subscription.*` events.
4. **Android.** See `android/README.md`, then set `ANDROID_CERT_SHA256`.
5. **Claude.** Settings → Connectors → Add custom connector → `https://DOMAIN/mcp`.

Upgrade by re-running the script, or use `docker compose pull && docker compose up -d`
with `STMTFORGE_IMAGE=ghcr.io/madhav921/stmtforge-cloud:latest`.

## Runbook

| Task | Command (in `/opt/stmtforge/deploy`) |
|---|---|
| Status / logs | `docker compose ps` · `docker compose logs -f api` |
| Scale API | `docker compose up -d --scale api=3` |
| Monitoring | `docker compose --profile monitoring up -d`, then `ssh -L 3000:127.0.0.1:3000 your-vps` → http://localhost:3000 (Grafana is never exposed publicly) |
| Restore backup | `docker compose exec -T postgres pg_restore -U stmtforge -d stmtforge --clean < backups/stmtforge-YYYY-MM-DD.dump` |
| Rotate session secret | Change `STMTFORGE_SECRET_KEY` and restart. Users stay signed in; pending OAuth consents and CSRF tokens reset. |
| Give a user Pro manually | `docker compose exec postgres psql -U stmtforge -c "update users set plan='pro', plan_expires_at=NULL where email='x@y.com'"` |

## Configuration reference

See `deploy/.env.example`. Key settings: `STMTFORGE_BASE_URL` (Compose derives it
from `DOMAIN`), `DATABASE_URL`, `REDIS_URL`, `FREE_PARSES` / `FREE_ANALYSES` /
`PRO_PARSES` / `PRO_ANALYSES` / `PRO_PRICE_INR`, `PARSE_CONCURRENCY`,
`WEB_CONCURRENCY`, `METRICS_TOKEN`, `OWNER_EMAILS`, and `STMTFORGE_DEV_LOGIN` (dev and CI only;
refused when `STMTFORGE_ENV=prod`).
