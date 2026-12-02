"""Data access for StmtForge Cloud. Synchronous; callers run it in a worker thread."""

from __future__ import annotations

import hashlib
import json
import hmac
import secrets
import time
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import and_, delete, func, insert, select, update
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError

from stmtforge.cloud import db as T
from stmtforge.cloud.security import FieldCipher, hash_token, new_token
from stmtforge.suggestor.spend_vector import _extract_merchant


def now() -> int:
    return int(time.time())


def period(ts: int | None = None) -> str:
    return datetime.fromtimestamp(ts or now(), tz=timezone.utc).strftime("%Y-%m")


def _to_date(s) -> date | None:
    if not s:
        return None
    if isinstance(s, date):
        return s
    try:
        return date.fromisoformat(str(s)[:10])
    except ValueError:
        return None


class Repo:
    def __init__(self, engine: Engine, data_key: bytes, secret_key: bytes,
                 owner_emails: frozenset = frozenset(), allow_dev_owner: bool = False):
        self.engine = engine
        self.owner_emails = owner_emails
        self.allow_dev_owner = allow_dev_owner
        self.cipher = FieldCipher(data_key)
        self._fp_key = secret_key

    # ── users ────────────────────────────────────────────────────────────────

    def upsert_google_user(self, sub: str, email: str, name: str | None) -> dict:
        email = email.strip().lower()
        with self.engine.begin() as c:
            row = c.execute(select(T.users).where(T.users.c.google_sub == sub)).mappings().first()
            if row is None:
                row = c.execute(select(T.users).where(T.users.c.email == email)).mappings().first()
            if row is None:
                uid = "u_" + secrets.token_hex(12)
                c.execute(insert(T.users).values(
                    id=uid, google_sub=sub, email=email, name=name, plan="free",
                    created_at=now(), last_login_at=now()))
            else:
                uid = row["id"]
                c.execute(update(T.users).where(T.users.c.id == uid).values(
                    google_sub=sub, email=email, name=name or row["name"], last_login_at=now()))
        return self.get_user(uid)

    def get_user(self, user_id: str) -> dict | None:
        with self.engine.connect() as c:
            row = c.execute(select(T.users).where(T.users.c.id == user_id)).mappings().first()
        if row is None:
            return None
        user = dict(row)
        if user["plan"] != "free" and user["plan_expires_at"] and user["plan_expires_at"] < now():
            user["plan"] = "free"  # grace handled by webhook; expired = free
        if self.is_owner(user):
            user["plan"] = "owner"
        return user

    def is_owner(self, user: dict) -> bool:
        """The service owner gets every feature without quotas. Only a Google-verified
        sign-in counts (dev logins only where dev login itself is allowed)."""
        sub = user.get("google_sub") or ""
        return (user.get("email", "").lower() in self.owner_emails and bool(sub)
                and (not sub.startswith("dev:") or self.allow_dev_owner))

    def set_plan(self, user_id: str, plan: str, expires_at: int | None = None,
                 subscription_id: str | None = None) -> bool:
        values = {"plan": plan, "plan_expires_at": expires_at}
        if subscription_id:
            values["razorpay_subscription_id"] = subscription_id
        with self.engine.begin() as c:
            return c.execute(update(T.users).where(T.users.c.id == user_id).values(**values)).rowcount > 0

    def delete_user(self, user_id: str) -> None:
        """Right to erasure: everything about the user goes (FK cascades)."""
        with self.engine.begin() as c:
            for tbl in (T.transactions, T.statements, T.tokens, T.oauth_codes, T.user_cards, T.usage):
                c.execute(delete(tbl).where(tbl.c.user_id == user_id))
            c.execute(delete(T.users).where(T.users.c.id == user_id))

    # ── tokens ───────────────────────────────────────────────────────────────

    def create_token(self, kind: str, user_id: str, ttl: int | None, *, client_id: str | None = None,
                     scopes: list[str] | None = None, resource: str | None = None,
                     label: str | None = None, family: str | None = None,
                     prefix: str = "") -> str:
        raw = new_token(prefix)
        with self.engine.begin() as c:
            c.execute(insert(T.tokens).values(
                token_hash=hash_token(raw), kind=kind, user_id=user_id, client_id=client_id,
                scopes=" ".join(scopes or []), resource=resource, label=label, family=family,
                expires_at=(now() + ttl) if ttl else None, created_at=now()))
        return raw

    def get_token(self, raw: str, kinds: tuple[str, ...]) -> dict | None:
        if not raw:
            return None
        with self.engine.connect() as c:
            row = c.execute(select(T.tokens).where(and_(
                T.tokens.c.token_hash == hash_token(raw), T.tokens.c.kind.in_(kinds)))).mappings().first()
        if row is None or (row["expires_at"] and row["expires_at"] < now()):
            return None
        return dict(row)

    def delete_token(self, raw: str) -> None:
        with self.engine.begin() as c:
            c.execute(delete(T.tokens).where(T.tokens.c.token_hash == hash_token(raw)))

    def revoke_family(self, family: str) -> None:
        with self.engine.begin() as c:
            c.execute(delete(T.tokens).where(T.tokens.c.family == family))

    def list_tokens(self, user_id: str) -> list[dict]:
        with self.engine.connect() as c:
            rows = c.execute(select(
                T.tokens.c.token_hash, T.tokens.c.kind, T.tokens.c.client_id, T.tokens.c.label,
                T.tokens.c.created_at, T.tokens.c.expires_at, T.tokens.c.family,
            ).where(and_(T.tokens.c.user_id == user_id, T.tokens.c.kind.in_(("personal", "refresh"))))
            ).mappings().all()
        return [{"id": r["token_hash"][:16], "kind": r["kind"], "client_id": r["client_id"],
                 "label": r["label"], "created_at": r["created_at"], "expires_at": r["expires_at"]}
                for r in rows]

    def revoke_token_by_id(self, user_id: str, token_id: str) -> bool:
        with self.engine.begin() as c:
            row = c.execute(select(T.tokens.c.token_hash, T.tokens.c.family).where(and_(
                T.tokens.c.user_id == user_id, T.tokens.c.token_hash.like(f"{token_id}%"),
                T.tokens.c.kind.in_(("personal", "refresh"))))).first()
            if row is None or len(token_id) < 16:
                return False
            if row.family:
                c.execute(delete(T.tokens).where(T.tokens.c.family == row.family))
            else:
                c.execute(delete(T.tokens).where(T.tokens.c.token_hash == row.token_hash))
            return True

    # ── OAuth (MCP connector) ────────────────────────────────────────────────

    def get_client(self, client_id: str) -> dict | None:
        with self.engine.connect() as c:
            row = c.execute(select(T.oauth_clients.c.info).where(
                T.oauth_clients.c.client_id == client_id)).first()
        return row[0] if row else None

    def save_client(self, client_id: str, info: dict) -> None:
        with self.engine.begin() as c:
            c.execute(insert(T.oauth_clients).values(client_id=client_id, info=info, created_at=now()))

    def save_oauth_request(self, client_id: str, params: dict, ttl: int = 900) -> str:
        rid = secrets.token_urlsafe(24)
        with self.engine.begin() as c:
            c.execute(insert(T.oauth_requests).values(id=rid, client_id=client_id, params=params,
                                                      expires_at=now() + ttl))
        return rid

    def get_oauth_request(self, rid: str) -> dict | None:
        with self.engine.connect() as c:
            row = c.execute(select(T.oauth_requests).where(T.oauth_requests.c.id == rid)).mappings().first()
        if row is None or row["expires_at"] < now():
            return None
        return dict(row)

    def delete_oauth_request(self, rid: str) -> None:
        with self.engine.begin() as c:
            c.execute(delete(T.oauth_requests).where(T.oauth_requests.c.id == rid))

    def save_code(self, code: str, client_id: str, user_id: str, data: dict, ttl: int = 300) -> None:
        with self.engine.begin() as c:
            c.execute(insert(T.oauth_codes).values(code_hash=hash_token(code), client_id=client_id,
                                                   user_id=user_id, data=data, expires_at=now() + ttl))

    def get_code(self, code: str) -> dict | None:
        with self.engine.connect() as c:
            row = c.execute(select(T.oauth_codes).where(
                T.oauth_codes.c.code_hash == hash_token(code))).mappings().first()
        if row is None or row["expires_at"] < now():
            return None
        return dict(row)

    def consume_code(self, code: str) -> bool:
        """Single use: True only for the first caller."""
        with self.engine.begin() as c:
            return c.execute(delete(T.oauth_codes).where(
                T.oauth_codes.c.code_hash == hash_token(code))).rowcount == 1

    def purge_expired(self) -> None:
        t = now()
        with self.engine.begin() as c:
            c.execute(delete(T.tokens).where(and_(T.tokens.c.expires_at.is_not(None), T.tokens.c.expires_at < t)))
            c.execute(delete(T.oauth_codes).where(T.oauth_codes.c.expires_at < t))
            c.execute(delete(T.oauth_requests).where(T.oauth_requests.c.expires_at < t))

    # ── statements & transactions ────────────────────────────────────────────

    def fingerprint(self, user_id: str, pdf_bytes: bytes) -> str:
        digest = hashlib.sha256(pdf_bytes).hexdigest()
        return hmac.new(self._fp_key, f"{user_id}:{digest}".encode(), hashlib.sha256).hexdigest()

    def find_statement_by_fingerprint(self, user_id: str, fp: str) -> dict | None:
        with self.engine.connect() as c:
            row = c.execute(select(T.statements).where(and_(
                T.statements.c.user_id == user_id, T.statements.c.file_fingerprint == fp))).mappings().first()
        return dict(row) if row else None

    def save_statement(self, user_id: str, bank: str, fp: str, txns: list[dict], source: str) -> dict:
        """Store parsed transactions. Returns the statement row; ``duplicate`` set
        when this exact file was uploaded before (then nothing new is stored)."""
        existing = self.find_statement_by_fingerprint(user_id, fp)
        if existing:
            return {**existing, "duplicate": True}
        sid = "st_" + secrets.token_hex(10)
        dates = sorted(d for d in (_to_date(t.get("date")) for t in txns) if d)
        total = round(sum(t["amount"] for t in txns if t["type"] == "debit"), 2)
        rows = [{
            "user_id": user_id, "statement_id": sid, "date": _to_date(t.get("date")),
            "description_enc": self.cipher.encrypt(t.get("description", ""), user_id),
            "merchant": _extract_merchant(t.get("description", "")),
            "amount": float(t["amount"]), "type": t["type"], "category": t["category"],
        } for t in txns]
        stmt = {"id": sid, "user_id": user_id, "bank": bank, "file_fingerprint": fp,
                "period_start": dates[0] if dates else None,
                "period_end": dates[-1] if dates else None,
                "transaction_count": len(txns), "total_debits": total, "source": source,
                "created_at": now()}
        try:
            with self.engine.begin() as c:
                c.execute(insert(T.statements).values(**stmt))
                if rows:
                    c.execute(insert(T.transactions), rows)
        except IntegrityError:  # concurrent upload of the same file
            return {**(self.find_statement_by_fingerprint(user_id, fp) or stmt), "duplicate": True}
        return {**stmt, "duplicate": False}

    def list_statements(self, user_id: str) -> list[dict]:
        with self.engine.connect() as c:
            rows = c.execute(select(
                T.statements.c.id, T.statements.c.bank, T.statements.c.period_start,
                T.statements.c.period_end, T.statements.c.transaction_count,
                T.statements.c.total_debits, T.statements.c.source, T.statements.c.created_at,
            ).where(T.statements.c.user_id == user_id).order_by(
                T.statements.c.period_end.desc())).mappings().all()
        return [{**dict(r), "period_start": str(r["period_start"] or ""),
                 "period_end": str(r["period_end"] or "")} for r in rows]

    def delete_statement(self, user_id: str, statement_id: str) -> bool:
        with self.engine.begin() as c:
            c.execute(delete(T.transactions).where(and_(
                T.transactions.c.user_id == user_id, T.transactions.c.statement_id == statement_id)))
            return c.execute(delete(T.statements).where(and_(
                T.statements.c.user_id == user_id, T.statements.c.id == statement_id))).rowcount > 0

    def get_transactions(self, user_id: str, *, months: int | None = None,
                         date_from: str | None = None, date_to: str | None = None,
                         category: str | None = None, txn_type: str | None = None,
                         statement_id: str | None = None, limit: int | None = None) -> list[dict]:
        q = select(T.transactions, T.statements.c.bank).join(
            T.statements, T.statements.c.id == T.transactions.c.statement_id
        ).where(T.transactions.c.user_id == user_id)
        if months:
            # anchor to the user's latest transaction so stale uploads still analyse
            latest = self.latest_txn_date(user_id) or date.today()
            q = q.where(T.transactions.c.date >= latest - timedelta(days=int(months * 30.44)))
        if date_from:
            q = q.where(T.transactions.c.date >= _to_date(date_from))
        if date_to:
            q = q.where(T.transactions.c.date <= _to_date(date_to))
        if category:
            q = q.where(T.transactions.c.category == category)
        if txn_type:
            q = q.where(T.transactions.c.type == txn_type)
        if statement_id:
            q = q.where(T.transactions.c.statement_id == statement_id)
        q = q.order_by(T.transactions.c.date.desc(), T.transactions.c.id.desc())
        if limit:
            q = q.limit(limit)
        with self.engine.connect() as c:
            rows = c.execute(q).mappings().all()
        return [{
            "date": str(r["date"]) if r["date"] else None,
            "description": self.cipher.decrypt(r["description_enc"], user_id),
            "amount": r["amount"], "type": r["type"], "category": r["category"],
            "bank": r["bank"], "statement_id": r["statement_id"],
        } for r in rows]

    def latest_txn_date(self, user_id: str) -> date | None:
        with self.engine.connect() as c:
            d = c.execute(select(func.max(T.transactions.c.date)).where(
                T.transactions.c.user_id == user_id)).scalar()
        return _to_date(d)

    # ── cards ────────────────────────────────────────────────────────────────

    def get_user_cards(self, user_id: str) -> list[str]:
        with self.engine.connect() as c:
            return [r[0] for r in c.execute(select(T.user_cards.c.card_id).where(
                T.user_cards.c.user_id == user_id)).all()]

    def set_user_cards(self, user_id: str, card_ids: list[str]) -> None:
        with self.engine.begin() as c:
            c.execute(delete(T.user_cards).where(T.user_cards.c.user_id == user_id))
            if card_ids:
                c.execute(insert(T.user_cards), [{"user_id": user_id, "card_id": cid}
                                                  for cid in dict.fromkeys(card_ids)])

    # ── usage / billing ──────────────────────────────────────────────────────

    def get_usage(self, user_id: str) -> dict[str, int]:
        with self.engine.connect() as c:
            rows = c.execute(select(T.usage.c.event, T.usage.c.count).where(and_(
                T.usage.c.user_id == user_id, T.usage.c.period == period()))).all()
        return {r[0]: r[1] for r in rows}

    def increment_usage(self, user_id: str, event_name: str) -> None:
        p = period()
        with self.engine.begin() as c:
            n = c.execute(update(T.usage).where(and_(
                T.usage.c.user_id == user_id, T.usage.c.period == p, T.usage.c.event == event_name
            )).values(count=T.usage.c.count + 1)).rowcount
            if n == 0:
                try:
                    with c.begin_nested():
                        c.execute(insert(T.usage).values(user_id=user_id, period=p,
                                                         event=event_name, count=1))
                except IntegrityError:
                    c.execute(update(T.usage).where(and_(
                        T.usage.c.user_id == user_id, T.usage.c.period == p,
                        T.usage.c.event == event_name)).values(count=T.usage.c.count + 1))

    def webhook_processed(self, event_id: str) -> bool:
        with self.engine.connect() as c:
            return c.execute(select(T.webhook_events.c.event_id).where(
                T.webhook_events.c.event_id == event_id)).first() is not None

    def webhook_seen(self, event_id: str) -> bool:
        """Mark ``event_id`` processed; True if it already was."""
        try:
            with self.engine.begin() as c:
                c.execute(insert(T.webhook_events).values(event_id=event_id, received_at=now()))
            return False
        except IntegrityError:
            return True

    def user_by_subscription(self, sub_id: str) -> str | None:
        with self.engine.connect() as c:
            row = c.execute(select(T.users.c.id).where(
                T.users.c.razorpay_subscription_id == sub_id)).first()
        return row[0] if row else None

    # ── per-user secrets (Gmail link, PDF password hints) ───────────────────

    def _secrets_row(self, c, user_id: str):
        return c.execute(select(T.user_secrets).where(
            T.user_secrets.c.user_id == user_id)).mappings().first()

    def _upsert_secrets(self, user_id: str, **values) -> None:
        with self.engine.begin() as c:
            if self._secrets_row(c, user_id) is None:
                try:
                    with c.begin_nested():
                        c.execute(insert(T.user_secrets).values(user_id=user_id, **values))
                    return
                except IntegrityError:
                    pass
            c.execute(update(T.user_secrets).where(
                T.user_secrets.c.user_id == user_id).values(**values))

    def gmail_link(self, user_id: str) -> dict | None:
        """{'email', 'refresh_token', 'connected_at', 'last_sync'} or None."""
        with self.engine.connect() as c:
            row = self._secrets_row(c, user_id)
        if not row or not row["gmail_refresh_enc"]:
            return None
        try:
            token = self.cipher.decrypt(row["gmail_refresh_enc"], "gmail:" + user_id)
        except Exception:
            # Unreadable (e.g. the data key was rotated): treat it as not linked
            # so the user is asked to reconnect instead of hitting an error.
            return None
        return {"email": row["gmail_email"], "connected_at": row["gmail_connected_at"],
                "last_sync": row["gmail_last_sync"], "refresh_token": token}

    def set_gmail_link(self, user_id: str, email: str, refresh_token: str) -> None:
        self._upsert_secrets(user_id, gmail_email=email, gmail_connected_at=now(),
                             gmail_refresh_enc=self.cipher.encrypt(refresh_token, "gmail:" + user_id))

    def clear_gmail_link(self, user_id: str) -> None:
        self._upsert_secrets(user_id, gmail_email=None, gmail_refresh_enc=None,
                             gmail_connected_at=None, gmail_last_sync=None)
        with self.engine.begin() as c:
            c.execute(delete(T.gmail_seen).where(T.gmail_seen.c.user_id == user_id))

    def set_gmail_synced(self, user_id: str, ts: int | None = None) -> None:
        self._upsert_secrets(user_id, gmail_last_sync=ts or now())

    def pdf_profile(self, user_id: str) -> dict:
        with self.engine.connect() as c:
            row = self._secrets_row(c, user_id)
        if not row or not row["pdf_profile_enc"]:
            return {}
        try:
            return json.loads(self.cipher.decrypt(row["pdf_profile_enc"], "pdf:" + user_id))
        except Exception:
            return {}

    def set_pdf_profile(self, user_id: str, profile: dict) -> None:
        enc = self.cipher.encrypt(json.dumps(profile), "pdf:" + user_id) if profile else None
        self._upsert_secrets(user_id, pdf_profile_enc=enc)
        # Statements that could not be opened before get another try.
        with self.engine.begin() as c:
            c.execute(delete(T.gmail_seen).where(and_(T.gmail_seen.c.user_id == user_id,
                                                      T.gmail_seen.c.status == "locked")))

    def gmail_msg_key(self, user_id: str, message_id: str) -> str:
        return hmac.new(self._fp_key, f"gmail:{user_id}:{message_id}".encode(),
                        hashlib.sha256).hexdigest()

    def gmail_seen_keys(self, user_id: str) -> set[str]:
        with self.engine.connect() as c:
            return {r[0] for r in c.execute(select(T.gmail_seen.c.msg_key).where(
                T.gmail_seen.c.user_id == user_id))}

    def clear_gmail_seen(self, user_id: str, statuses: tuple[str, ...] | None = None) -> None:
        """Forget which messages were looked at, so a re-check sees them again."""
        cond = T.gmail_seen.c.user_id == user_id
        if statuses:
            cond = and_(cond, T.gmail_seen.c.status.in_(statuses))
        with self.engine.begin() as c:
            c.execute(delete(T.gmail_seen).where(cond))

    def gmail_seen_counts(self, user_id: str) -> dict[str, int]:
        with self.engine.connect() as c:
            rows = c.execute(select(T.gmail_seen.c.status, func.count())
                             .where(T.gmail_seen.c.user_id == user_id)
                             .group_by(T.gmail_seen.c.status)).all()
        return {r[0]: r[1] for r in rows}

    def mark_gmail_seen(self, user_id: str, msg_key: str, status: str) -> None:
        with self.engine.begin() as c:
            c.execute(delete(T.gmail_seen).where(and_(T.gmail_seen.c.user_id == user_id,
                                                      T.gmail_seen.c.msg_key == msg_key)))
            c.execute(insert(T.gmail_seen).values(user_id=user_id, msg_key=msg_key,
                                                  status=status, at=now()))
