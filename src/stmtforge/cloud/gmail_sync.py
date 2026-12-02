"""One-click statement import from Gmail for StmtForge Cloud.

Reuses the local fetcher's rules (:class:`stmtforge.gmail.rules.GmailRules`):
same search keywords, allowed bank sender domains, exclusions and attachment
scope filters. Differences for a multi-user, serverless host:

* Gmail access is a per-user OAuth grant with the read-only scope; the refresh
  token is stored encrypted and can be revoked from the app at any time.
* Nothing from the mailbox is stored: PDFs are parsed in memory and dropped,
  message ids are kept only as HMACs so a message is not processed twice.
* Work is done in time-boxed batches (serverless request limits); the client
  calls ``sync`` again while ``remaining`` > 0.
"""

from __future__ import annotations

import base64
import re
import time
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path

import httpx
import yaml

from stmtforge.cloud.accounts import Accounts
from stmtforge.cloud.repo import Repo, now
from stmtforge.cloud.settings import Settings
from stmtforge.gmail.rules import GmailRules
from stmtforge.mcp import service
from stmtforge.mcp.billing import BillingError
from stmtforge.utils.config import _generate_dob_patterns, get_all_passwords
from stmtforge.utils.scope_filter import extract_pdf_preview_text, is_irrelevant_statement_text

GMAIL_SCOPE = "https://www.googleapis.com/auth/gmail.readonly"
GMAIL_API = "https://gmail.googleapis.com/gmail/v1/users/me"
GOOGLE_TOKEN = "https://oauth2.googleapis.com/token"
GOOGLE_REVOKE = "https://oauth2.googleapis.com/revoke"
TIME_BUDGET = 35.0          # seconds of work per sync call (serverless limit is 60)
MAX_LIST = 600              # message ids considered per sync run
MAX_PASSWORDS = 220
FIRST_RUN_MONTHS = 24       # how far back a first import looks
FULL_RESCAN_MONTHS = 48


class GmailError(service.StmtForgeError):
    pass


@lru_cache(maxsize=1)
def rules() -> GmailRules:
    cfg = yaml.safe_load((Path(service.__file__).parents[1] / "config_template.yaml").read_text())
    return GmailRules(cfg)


# ── password hints ───────────────────────────────────────────────────────────

_DOB = re.compile(r"^\d{8}$")
_PAN = re.compile(r"^[A-Za-z]{5}\d{4}[A-Za-z]$")


def clean_profile(data: dict) -> dict:
    """Validate the user's PDF-password hints."""
    out: dict = {}
    dob = re.sub(r"\D", "", str(data.get("dob") or ""))
    if dob:
        if not _DOB.match(dob):
            raise ValueError("Date of birth must be DDMMYYYY.")
        out["dob"] = dob
    pan = str(data.get("pan") or "").strip().upper()
    if pan:
        if not _PAN.match(pan):
            raise ValueError("PAN must look like ABCDE1234F.")
        out["pan"] = pan
    name = re.sub(r"[^A-Za-z ]", "", str(data.get("name") or "")).strip()[:60]
    if name:
        out["name"] = name
    last4 = [re.sub(r"\D", "", str(x))[-4:] for x in (data.get("card_last4") or [])][:10]
    out["card_last4"] = [x for x in last4 if len(x) == 4]
    custom = [str(x)[:64] for x in (data.get("custom") or []) if str(x).strip()][:20]
    out["custom"] = custom
    return {k: v for k, v in out.items() if v}


def public_profile(p: dict) -> dict:
    """What the UI may show back: enough to recognise, not the secret itself."""
    def mask(s: str, keep: int = 2) -> str:
        return s[:keep] + "•" * max(0, len(s) - keep * 2) + s[-keep:] if len(s) > keep * 2 else "•" * len(s)
    return {"dob": mask(p["dob"]) if p.get("dob") else None,
            "pan": mask(p["pan"]) if p.get("pan") else None,
            "name": p.get("name"), "card_last4": p.get("card_last4", []),
            "custom_count": len(p.get("custom", [])), "configured": bool(p)}


def password_candidates(p: dict) -> list[str]:
    """Password guesses for a locked statement, in rough order of likelihood.

    Indian issuers build the password from the cardholder's name, date of birth,
    PAN or card digits, and each one does it differently: HDFC and ICICI use the
    first four letters of the name plus DDMM, SBI Card uses DDMMYYYY, Amex uses
    the surname plus the last four digits, and so on. Rather than guess the
    issuer, every common combination of what the user saved is tried.
    """
    dob = p.get("dob", "")
    dd, mm, yyyy = (dob[:2], dob[2:4], dob[4:]) if len(dob) == 8 else ("", "", "")
    yy = yyyy[2:] if yyyy else ""
    pan = p.get("pan", "")
    last4s = p.get("card_last4", [])

    words = [w for w in re.split(r"\s+", p.get("name", "")) if w]
    stems: list[str] = []
    for w in ([words[0]] if words else []) + ([words[-1]] if len(words) > 1 else []):
        stems += [w[:4], w[:5], w]
    if len(words) > 1:
        stems.append("".join(words))
    names: list[str] = []
    for stem in stems:
        names += [stem.upper(), stem.lower(), stem.capitalize()]

    dates = [d for d in (dob, dd + mm, dd + mm + yy, yyyy + mm + dd, mm + dd + yyyy,
                         dd + mm + yyyy, yyyy) if d]
    pans = [pan, pan.lower()] if pan else []

    out: list[str] = []
    out += p.get("custom", [])              # whatever the user typed wins
    out += [n + (dd + mm) for n in names]   # HDFC / ICICI / Axis / IDFC / Kotak
    out += dates                            # SBI Card / Yes / Federal / CSB
    out += pans
    for n in names:                         # Amex and similar: name + card digits
        out += [n + l for l in last4s]
    for d in (dd + mm, dob):
        out += [d + l for l in last4s if d] + [l + d for l in last4s if d]
    out += [n + d for n in names for d in dates if d != dd + mm]
    out += [pn + d for pn in pans for d in dates]
    out += [pn[:5] + (dd + mm) for pn in pans if len(pn) >= 5 and dd]
    out += last4s
    out += names
    # Anything the shared local generator produces that we have not already.
    out += get_all_passwords({"pdf_passwords": {
        "dob_patterns": _generate_dob_patterns(dob) if dob else [],
        "pan_numbers": [pan] if pan else [], "name_passwords": names[:6],
        "custom_passwords": p.get("custom", [])}})
    return list(dict.fromkeys(x for x in out if x))[:MAX_PASSWORDS]


# ── sync ─────────────────────────────────────────────────────────────────────

class GmailSync:
    def __init__(self, repo: Repo, accounts: Accounts, settings: Settings):
        self.repo, self.accounts, self.s = repo, accounts, settings

    async def status(self, user: dict) -> dict:
        link = await self.accounts._t(self.repo.gmail_link, user["id"])
        seen = await self.accounts._t(self.repo.gmail_seen_counts, user["id"]) if link else {}
        return {"available": self.s.google_enabled, "connected": bool(link),
                "email": link and link["email"], "last_sync": link and link["last_sync"],
                "seen": seen}

    async def _access_token(self, user: dict, http: httpx.AsyncClient) -> str:
        link = await self.accounts._t(self.repo.gmail_link, user["id"])
        if not link:
            raise GmailError("Gmail is not connected. Connect it from the Import tab first.")
        r = await http.post(GOOGLE_TOKEN, data={
            "client_id": self.s.google_client_id, "client_secret": self.s.google_client_secret,
            "refresh_token": link["refresh_token"], "grant_type": "refresh_token"})
        if r.status_code != 200:
            if r.status_code in (400, 401):  # revoked or expired grant
                await self.accounts._t(self.repo.clear_gmail_link, user["id"])
            raise GmailError("Gmail access was revoked or expired. Please connect Gmail again.")
        return r.json()["access_token"]

    async def disconnect(self, user: dict) -> dict:
        link = await self.accounts._t(self.repo.gmail_link, user["id"])
        if link:
            try:
                async with httpx.AsyncClient(timeout=10) as http:
                    await http.post(GOOGLE_REVOKE, data={"token": link["refresh_token"]})
            except httpx.HTTPError:
                pass  # local unlink still happens
        await self.accounts._t(self.repo.clear_gmail_link, user["id"])
        return {"connected": False}

    def _query(self, last_sync: int | None, full: bool, months: int | None = None) -> str:
        """The local fetcher's query, unchanged: date window, a PDF attachment and
        a statement keyword. Sender filtering happens after the search, so an
        email from a bank we don't list yet is reported rather than invisible."""
        r = rules()
        search = r.gmail_config["search"]
        if months:
            days = months * 31
        elif full:
            days = FULL_RESCAN_MONTHS * 31
        elif last_sync:
            days = None
        else:
            days = FIRST_RUN_MONTHS * 31
        if days is None:
            start = datetime.fromtimestamp(last_sync, timezone.utc) - timedelta(
                days=search.get("incremental_lookback_days", 45))
        else:
            start = datetime.now(timezone.utc) - timedelta(days=days)
        return (f"after:{start:%Y/%m/%d} has:attachment filename:pdf "
                f"({r.keyword_clause()})")

    async def _list(self, http, query: str) -> list[str]:
        ids, token = [], None
        while len(ids) < MAX_LIST:
            params = {"q": query, "maxResults": 100}
            if token:
                params["pageToken"] = token
            r = await http.get(f"{GMAIL_API}/messages", params=params)
            if r.status_code == 403:
                raise GmailError("Gmail API refused access. Reconnect Gmail and allow read access.")
            r.raise_for_status()
            data = r.json()
            ids += [m["id"] for m in data.get("messages", [])]
            token = data.get("nextPageToken")
            if not token:
                break
        return ids[:MAX_LIST]

    async def sync(self, user: dict, full: bool = False, months: int | None = None,
                   recheck: bool = False) -> dict:
        started = time.monotonic()
        uid = user["id"]
        link = await self.accounts._t(self.repo.gmail_link, uid)
        if not link:
            raise GmailError("Gmail is not connected. Connect it from the Import tab first.")
        if recheck:
            # Statements skipped or locked on an earlier pass get another look;
            # ones already imported stay out of the way (they would dedupe anyway).
            await self.accounts._t(self.repo.clear_gmail_seen, uid,
                                   ("skipped", "locked", "failed"))
        passwords = password_candidates(await self.accounts._t(self.repo.pdf_profile, uid))
        results: list[dict] = []
        counts: dict[str, int] = {}
        found = 0
        async with httpx.AsyncClient(timeout=20) as http:
            http.headers["authorization"] = "Bearer " + await self._access_token(user, http)
            ids = await self._list(http, self._query(link["last_sync"], full, months))
            found = len(ids)
            seen = await self.accounts._t(self.repo.gmail_seen_keys, uid)
            todo = [(i, self.repo.gmail_msg_key(uid, i)) for i in ids]
            todo = [(i, k) for i, k in todo if k not in seen]
            done = 0
            for msg_id, key in todo:
                if time.monotonic() - started > TIME_BUDGET:
                    break
                try:
                    status, items = await self._process(http, user, msg_id, passwords)
                except BillingError as exc:
                    results.append({"status": "quota", "reason": str(exc)})
                    return self._report(found, counts, results, len(todo) - done, quota=True)
                except (httpx.HTTPError, KeyError, ValueError) as exc:
                    status = "failed"
                    items = [{"status": "failed", "reason": f"Could not read this email ({type(exc).__name__})."}]
                counts[status] = counts.get(status, 0) + 1
                results += items
                await self.accounts._t(self.repo.mark_gmail_seen, uid, key, status)
                done += 1
        remaining = len(todo) - done
        if remaining == 0:
            await self.accounts._t(self.repo.set_gmail_synced, uid, now())
        return self._report(found, counts, results, remaining)

    @staticmethod
    def _report(found, counts, results, remaining, quota=False) -> dict:
        return {"found": found, "counts": counts, "results": results[-60:],
                "remaining": remaining, "done": remaining == 0 or quota,
                "quota_reached": quota}

    async def _process(self, http, user: dict, msg_id: str, passwords: list[str]):
        r = rules()
        resp = await http.get(f"{GMAIL_API}/messages/{msg_id}", params={"format": "full"})
        resp.raise_for_status()
        msg = resp.json()
        info = r.headers_info(msg)
        base = {"subject": info["subject"][:140] or "(no subject)", "date": info["date"]}

        def skipped(reason: str):
            return "skipped", [{**base, "status": "skipped", "reason": reason}]

        if not r._is_allowed_sender(info["sender"]):
            domain = info["sender"].split("@")[-1][:60] or "unknown sender"
            return skipped(f"Sender {domain} is not on the bank list")
        if not r._is_credit_card_email(info["subject"], info["snippet"]):
            return skipped("Not a credit card statement (savings, loan or deposit)")

        items, status = [], None
        rank = {"skipped": 0, "duplicate": 1, "failed": 2, "locked": 3, "imported": 4}
        for part in r._get_all_parts(msg.get("payload", {})):
            filename = part.get("filename", "")
            att_id = (part.get("body") or {}).get("attachmentId")
            if not filename.lower().endswith(".pdf") or not att_id:
                continue
            if r._is_irrelevant_attachment(filename):
                items.append({**base, "status": "skipped", "file": filename,
                              "reason": f"{filename} is not a statement"})
                status = status or "skipped"

                continue
            size = (part.get("body") or {}).get("size", 0)
            if size > service.MAX_PDF_BYTES:
                items.append({**base, "status": "failed", "file": filename,
                              "reason": f"Attachment is {size // (1024 * 1024)} MB, over the "
                                        f"{service.MAX_PDF_BYTES // (1024 * 1024)} MB limit"})
                status = "failed" if status != "imported" else status
                continue
            a = await http.get(f"{GMAIL_API}/messages/{msg_id}/attachments/{att_id}")
            a.raise_for_status()
            pdf = base64.urlsafe_b64decode(a.json()["data"] + "==")
            bank = r._identify_bank(info["sender"], filename, info["subject"])
            if bank == "unknown":
                bank = (r._identify_card_info(info["subject"], filename)[1]) or "unknown"
            if is_irrelevant_statement_text(extract_pdf_preview_text(pdf_bytes=pdf, max_pages=2)):
                items.append({**base, "status": "skipped", "file": filename,
                              "reason": "Document is not a credit card statement"})
                status = status or "skipped"
                continue
            try:
                res = await self.accounts.upload_statement(
                    user, pdf, passwords, None if bank == "unknown" else bank, "gmail",
                    trusted_source=True)
                st = "duplicate" if res["duplicate"] else "imported"
                item = {**base, "status": st, "file": filename,
                        "bank": res.get("bank_name") or bank,
                        "transactions": res["statement"].get("transaction_count"),
                        "spend": res["statement"].get("total_debits")}
                warn = (res.get("warnings") or [None])[0]
                if st == "imported" and warn:
                    item["reason"] = warn
                items.append(item)
            except service.StmtForgeError as exc:
                locked = "password" in str(exc).lower()
                st = "locked" if locked else "failed"
                items.append({**base, "status": st, "file": filename, "bank": bank,
                              "reason": ("Password-protected and none of your hints opened it"
                                         if locked else str(exc)[:200])})
            if status is None or rank[st] > rank[status]:
                status = st
        if status is None:
            return skipped("No statement PDF attached")
        return status, items
