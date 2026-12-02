"""Runtime configuration for StmtForge Cloud, read once from the environment."""

from __future__ import annotations

import base64
import os
from dataclasses import dataclass, field
from functools import lru_cache


def _int(name: str, default: int) -> int:
    return int(os.getenv(name, str(default)))


@dataclass(frozen=True)
class PlanLimits:
    name: str
    parses: int          # statements parsed per month
    analyses: int        # recommendation / portfolio runs per month
    price_inr: int


@dataclass(frozen=True)
class Settings:
    base_url: str
    database_url: str
    redis_url: str | None
    secret_key: bytes            # signs cookies / CSRF tokens
    data_key: bytes              # AES-256-GCM key for transaction descriptions
    google_client_id: str | None
    google_client_secret: str | None
    dev_login: bool
    razorpay_key_id: str | None
    razorpay_key_secret: str | None
    razorpay_plan_id: str | None
    razorpay_webhook_secret: str | None
    metrics_token: str | None
    android_package: str | None
    android_cert_sha256: list[str] = field(default_factory=list)
    owner_emails: frozenset = frozenset()
    parse_concurrency: int = 4
    access_token_ttl: int = 3600
    refresh_token_ttl: int = 30 * 86400
    session_ttl: int = 14 * 86400
    plans: dict[str, PlanLimits] = field(default_factory=dict)

    @property
    def secure_cookies(self) -> bool:
        return self.base_url.startswith("https://")

    @property
    def google_enabled(self) -> bool:
        return bool(self.google_client_id and self.google_client_secret)

    @property
    def billing_enabled(self) -> bool:
        return bool(self.razorpay_key_id and self.razorpay_key_secret and self.razorpay_plan_id)


def _key(name: str, *, required_in_prod: bool) -> bytes:
    raw = os.getenv(name, "")
    if raw:
        try:
            key = base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4))
        except Exception as exc:  # pragma: no cover
            raise RuntimeError(f"{name} must be urlsafe base64") from exc
        if len(key) != 32:
            raise RuntimeError(f"{name} must decode to 32 bytes (use `stmtforge-cloud genkey`)")
        return key
    if required_in_prod and os.getenv("STMTFORGE_ENV", "dev") == "prod":
        raise RuntimeError(f"{name} is required when STMTFORGE_ENV=prod")
    # Dev fallback: stable per process only. Never used in prod (checked above).
    return os.urandom(32) if os.getenv("STMTFORGE_ENV") == "test" else b"dev-key-do-not-use-in-prod-32by"[:32].ljust(32, b"!")


def _is_local(url: str) -> bool:
    from urllib.parse import urlparse
    return (urlparse(url).hostname or "") in ("localhost", "127.0.0.1", "::1")


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    base_url = os.getenv("STMTFORGE_BASE_URL", "http://localhost:8000").rstrip("/")
    # Fail closed: any deployment reachable on a real hostname is production,
    # whatever STMTFORGE_ENV says, so dev keys and dev login can never leak there.
    if not _is_local(base_url) and os.getenv("STMTFORGE_ENV") != "test":
        os.environ["STMTFORGE_ENV"] = "prod"
    prod = os.getenv("STMTFORGE_ENV", "dev") == "prod"
    dev_login = os.getenv("STMTFORGE_DEV_LOGIN", "0") == "1"
    if prod and dev_login:
        raise RuntimeError("STMTFORGE_DEV_LOGIN must not be enabled in prod")
    return Settings(
        base_url=base_url,
        database_url=os.getenv("DATABASE_URL", "sqlite:///data/stmtforge_cloud.db"),
        redis_url=os.getenv("REDIS_URL") or None,
        secret_key=_key("STMTFORGE_SECRET_KEY", required_in_prod=True),
        data_key=_key("STMTFORGE_DATA_KEY", required_in_prod=True),
        google_client_id=os.getenv("GOOGLE_CLIENT_ID") or None,
        google_client_secret=os.getenv("GOOGLE_CLIENT_SECRET") or None,
        dev_login=dev_login,
        razorpay_key_id=os.getenv("RAZORPAY_KEY_ID") or None,
        razorpay_key_secret=os.getenv("RAZORPAY_KEY_SECRET") or None,
        razorpay_plan_id=os.getenv("RAZORPAY_PLAN_ID") or None,
        razorpay_webhook_secret=os.getenv("RAZORPAY_WEBHOOK_SECRET") or None,
        metrics_token=os.getenv("METRICS_TOKEN") or None,
        android_package=os.getenv("ANDROID_PACKAGE") or None,
        android_cert_sha256=[s.strip() for s in os.getenv("ANDROID_CERT_SHA256", "").split(",") if s.strip()],
        owner_emails=frozenset(e.strip().lower() for e in os.getenv("OWNER_EMAILS", "").split(",")
                               if e.strip()),
        parse_concurrency=_int("PARSE_CONCURRENCY", 4),
        plans={
            "free": PlanLimits("free", _int("FREE_PARSES", 5), _int("FREE_ANALYSES", 30), 0),
            "pro": PlanLimits("pro", _int("PRO_PARSES", 100), _int("PRO_ANALYSES", 1000),
                              _int("PRO_PRICE_INR", 199)),
            # The service owner (OWNER_EMAILS): every feature, no quotas.
            "owner": PlanLimits("owner", 10**9, 10**9, 0),
        },
    )
