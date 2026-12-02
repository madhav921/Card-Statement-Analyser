"""Database schema (SQLAlchemy Core) – PostgreSQL in production, SQLite for dev/tests.

Privacy model: statement PDFs and passwords are never stored. Transactions are
kept so users can come back to their history, with descriptions encrypted at
rest (AES-GCM, see security.FieldCipher). Users can export or erase everything.
"""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    Column,
    Date,
    Float,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    String,
    Table,
    Text,
    UniqueConstraint,
    create_engine,
    event,
)
from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.pool import NullPool

metadata = MetaData()

users = Table(
    "users", metadata,
    Column("id", String(32), primary_key=True),
    Column("google_sub", String(64), unique=True, nullable=True),
    Column("email", String(320), nullable=False, unique=True),
    Column("name", String(200)),
    Column("plan", String(16), nullable=False, default="free"),
    Column("plan_expires_at", BigInteger),          # unix ts; NULL = no expiry
    Column("razorpay_subscription_id", String(64)),
    Column("created_at", BigInteger, nullable=False),
    Column("last_login_at", BigInteger),
)

# One table for every bearer credential: browser sessions, OAuth access and
# refresh tokens (Claude connector, other MCP clients) and personal API tokens.
tokens = Table(
    "tokens", metadata,
    Column("token_hash", String(64), primary_key=True),
    Column("kind", String(16), nullable=False),     # web | access | refresh | personal
    Column("user_id", String(32), ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
    Column("client_id", String(64)),
    Column("scopes", String(200), default=""),
    Column("resource", String(300)),
    Column("label", String(100)),
    Column("family", String(32)),                   # links access+refresh of one grant
    Column("expires_at", BigInteger),
    Column("created_at", BigInteger, nullable=False),
    Index("ix_tokens_user", "user_id"),
    Index("ix_tokens_family", "family"),
)

oauth_clients = Table(
    "oauth_clients", metadata,
    Column("client_id", String(64), primary_key=True),
    Column("info", JSON, nullable=False),
    Column("created_at", BigInteger, nullable=False),
)

oauth_requests = Table(       # /authorize requests waiting for sign-in + consent
    "oauth_requests", metadata,
    Column("id", String(48), primary_key=True),
    Column("client_id", String(64), nullable=False),
    Column("params", JSON, nullable=False),
    Column("expires_at", BigInteger, nullable=False),
)

oauth_codes = Table(
    "oauth_codes", metadata,
    Column("code_hash", String(64), primary_key=True),
    Column("client_id", String(64), nullable=False),
    Column("user_id", String(32), ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
    Column("data", JSON, nullable=False),
    Column("expires_at", BigInteger, nullable=False),
)

statements = Table(
    "statements", metadata,
    Column("id", String(32), primary_key=True),
    Column("user_id", String(32), ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
    Column("bank", String(32), nullable=False),
    Column("file_fingerprint", String(64), nullable=False),  # HMAC(user, sha256(pdf))
    Column("period_start", Date),
    Column("period_end", Date),
    Column("transaction_count", Integer, nullable=False),
    Column("total_debits", Float, nullable=False, default=0),
    Column("source", String(16), nullable=False),            # web | mcp | api
    Column("created_at", BigInteger, nullable=False),
    UniqueConstraint("user_id", "file_fingerprint", name="uq_statement_file"),
)

transactions = Table(
    "transactions", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("user_id", String(32), ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
    Column("statement_id", String(32), ForeignKey("statements.id", ondelete="CASCADE"), nullable=False),
    Column("date", Date),
    Column("description_enc", Text, nullable=False),
    Column("merchant", String(64)),     # canonical brand only (e.g. "swiggy"), never raw text
    Column("amount", Float, nullable=False),
    Column("type", String(8), nullable=False),
    Column("category", String(40), nullable=False),
    Index("ix_txn_user_date", "user_id", "date"),
)

user_cards = Table(
    "user_cards", metadata,
    Column("user_id", String(32), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
    Column("card_id", String(64), primary_key=True),
)

usage = Table(
    "usage", metadata,
    Column("user_id", String(32), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
    Column("period", String(7), primary_key=True),   # YYYY-MM
    Column("event", String(32), primary_key=True),
    Column("count", Integer, nullable=False, default=0),
)

# Per-user secrets, all encrypted with the user id as AAD: the Gmail refresh
# token (read-only scope) and the hints used to open password-protected PDFs.
user_secrets = Table(
    "user_secrets", metadata,
    Column("user_id", String(32), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
    Column("gmail_email", String(320)),
    Column("gmail_refresh_enc", Text),
    Column("gmail_connected_at", BigInteger),
    Column("gmail_last_sync", BigInteger),
    Column("pdf_profile_enc", Text),
)

# Gmail messages already handled, keyed by HMAC(user, message id) so the
# table reveals nothing about the mailbox.
gmail_seen = Table(
    "gmail_seen", metadata,
    Column("user_id", String(32), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
    Column("msg_key", String(64), primary_key=True),
    Column("status", String(16), nullable=False),
    Column("at", BigInteger, nullable=False),
)

webhook_events = Table(
    "webhook_events", metadata,
    Column("event_id", String(100), primary_key=True),
    Column("received_at", BigInteger, nullable=False),
)


@lru_cache(maxsize=4)
def get_engine(url: str) -> Engine:
    if url.startswith("sqlite"):
        path = url.split("///", 1)[-1]
        if path and path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        engine = create_engine(url, connect_args={"check_same_thread": False, "timeout": 15})

        @event.listens_for(engine, "connect")
        def _sqlite_pragmas(dbapi_conn, _):  # pragma: no cover - trivial
            cur = dbapi_conn.cursor()
            cur.execute("PRAGMA foreign_keys=ON")
            cur.execute("PRAGMA journal_mode=WAL")
            cur.close()
    else:
        if url.startswith("postgres://"):
            url = "postgresql://" + url[len("postgres://"):]
        if url.startswith("postgresql://"):
            url = "postgresql+psycopg://" + url[len("postgresql://"):]
        connect_args: dict = {"connect_timeout": 10}
        if "sslmode=" not in url and not any(h in url for h in ("@localhost", "@127.0.0.1", "@postgres:", "@postgres/")):
            connect_args["sslmode"] = "require"  # managed Postgres: always TLS
        if ":6543" in url or "pooler." in url:
            # Behind PgBouncer in transaction mode (Supabase/Neon poolers):
            # server-side prepared statements must be off.
            connect_args["prepare_threshold"] = None
        if os.getenv("DB_POOL", "").lower() == "null" or os.getenv("VERCEL"):
            # Serverless: each instance is short-lived; let the external pooler pool.
            engine = create_engine(url, poolclass=NullPool, connect_args=connect_args)
        else:
            engine = create_engine(url, pool_size=10, max_overflow=10, pool_pre_ping=True,
                                   pool_recycle=1800, connect_args=connect_args)
    return engine


def init_db(engine: Engine) -> None:
    """Create tables if missing. Schema changes after v1 go through Alembic."""
    metadata.create_all(engine)
    if engine.dialect.name == "postgresql":
        _lock_down_postgres(engine)


def _lock_down_postgres(engine: Engine) -> None:
    """Defence in depth for hosted Postgres (e.g. Supabase, which publishes the
    ``public`` schema through its REST API to the anon/authenticated roles).

    Row-level security with no policies denies those roles every row; the app
    connects as the table owner, which RLS does not restrict. Grants to the
    API roles are revoked too, so the tables are invisible to the Data API.
    """
    with engine.begin() as c:
        roles = {r[0] for r in c.execute(text(
            "select rolname from pg_roles where rolname in ('anon','authenticated')"))}
        for table in metadata.sorted_tables:
            # table.name is from our own fixed SQLAlchemy metadata, not user
            # input; DDL identifiers can't be bound as query parameters.
            c.execute(text(f'ALTER TABLE "{table.name}" ENABLE ROW LEVEL SECURITY'))  # nosemgrep: avoid-sqlalchemy-text
            for role in roles:
                # role is drawn from the allowlisted query above (literally
                # 'anon'/'authenticated' only), not from user input.
                c.execute(text(f'REVOKE ALL ON TABLE "{table.name}" FROM {role}'))  # nosemgrep: avoid-sqlalchemy-text
