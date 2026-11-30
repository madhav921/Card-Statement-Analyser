"""Database schema (SQLAlchemy Core) – PostgreSQL in production, SQLite for dev/tests.

Privacy model: statement PDFs and passwords are never stored. Transactions are
kept so users can come back to their history, with descriptions encrypted at
rest (AES-GCM, see security.FieldCipher). Users can export or erase everything.
"""

from __future__ import annotations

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
from sqlalchemy.engine import Engine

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
        engine = create_engine(url, pool_size=10, max_overflow=10, pool_pre_ping=True,
                               pool_recycle=1800)
    return engine


def init_db(engine: Engine) -> None:
    """Create tables if missing. Schema changes after v1 go through Alembic."""
    metadata.create_all(engine)
