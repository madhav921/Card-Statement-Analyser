"""Metering interface for the StmtForge MCP tools.

Backends:

* :class:`NoBilling` – the free local server; nothing is metered.
* :class:`ApifyBilling` – when deployed as an Apify Actor (Standby mode).
  Apify authenticates callers and bills them pay-per-event; we only call
  ``Actor.charge``.
* ``stmtforge.cloud.metering.PlanBilling`` – the hosted StmtForge Cloud,
  where each signed-in user has a plan with monthly quotas.

Billable events
---------------
``statement-parse``  one PDF parsed successfully
``analysis``         one recommendation / portfolio / comparison run
Catalogue lookups, spend summaries and best-card-for-a-purchase are free.
"""

from __future__ import annotations

import hashlib
import hmac
from abc import ABC, abstractmethod
from typing import Mapping

EVENT_PARSE = "statement-parse"
EVENT_ANALYSIS = "analysis"
BILLABLE_EVENTS = (EVENT_PARSE, EVENT_ANALYSIS)


class BillingError(Exception):
    """Raised when a call is not allowed (not signed in, quota used, budget hit)."""


class Billing(ABC):
    @abstractmethod
    async def check(self, event: str, headers: Mapping[str, str] | None) -> None:
        """Raise BillingError if the caller may not trigger ``event`` now."""

    @abstractmethod
    async def record(self, event: str, headers: Mapping[str, str] | None) -> None:
        """Record (and bill) one successful ``event``."""

    def usage(self, headers: Mapping[str, str] | None) -> dict:
        return {"billing": "none", "note": "This server is not metered."}


class NoBilling(Billing):
    async def check(self, event, headers):
        return None

    async def record(self, event, headers):
        return None


class ApifyBilling(Billing):
    """Charges through Apify pay-per-event. Apify itself authenticates callers."""

    async def check(self, event, headers):
        if event not in BILLABLE_EVENTS:
            return
        from apify import Actor

        try:
            limit_hit = Actor.get_charging_manager().is_event_charge_limit_reached(event)
        except Exception:
            return
        if limit_hit:
            raise BillingError(
                "Your Apify spending limit for this run is reached. Raise the "
                "maximum cost per run in Apify Console to continue.")

    async def record(self, event, headers):
        if event not in BILLABLE_EVENTS:
            return
        from apify import Actor

        await Actor.charge(event_name=event)

    def usage(self, headers) -> dict:
        return {"billing": "apify",
                "note": "Usage and charges are shown in your Apify Console."}


def verify_razorpay_signature(body: bytes, signature: str, secret: str) -> bool:
    """Razorpay signs webhook bodies with HMAC-SHA256 using the webhook secret."""
    if not secret:
        return False
    expected = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature or "")
