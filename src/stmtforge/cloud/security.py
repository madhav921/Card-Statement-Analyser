"""Tokens, hashing, field encryption and signed values."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import time

from cryptography.hazmat.primitives.ciphers.aead import AESGCM


def new_token(prefix: str = "", nbytes: int = 32) -> str:
    return prefix + secrets.token_urlsafe(nbytes)


def hash_token(token: str) -> str:
    """Tokens are stored only as SHA-256 hashes; a DB leak exposes no usable token."""
    return hashlib.sha256(token.encode()).hexdigest()


class FieldCipher:
    """AES-256-GCM for sensitive columns (transaction descriptions).

    Ciphertext format: base64url(nonce[12] || ciphertext+tag). The user id is
    bound as associated data, so a row copied to another user fails to decrypt.
    """

    def __init__(self, key: bytes):
        self._aead = AESGCM(key)

    def encrypt(self, plaintext: str, aad: str) -> str:
        nonce = os.urandom(12)
        ct = self._aead.encrypt(nonce, plaintext.encode(), aad.encode())
        return base64.urlsafe_b64encode(nonce + ct).decode()

    def decrypt(self, token: str, aad: str) -> str:
        raw = base64.urlsafe_b64decode(token.encode())
        return self._aead.decrypt(raw[:12], raw[12:], aad.encode()).decode()


class Signer:
    """Compact HMAC-signed, expiring values for cookies (OAuth state, CSRF)."""

    def __init__(self, key: bytes):
        self.key = key

    def sign(self, data: dict, ttl: int) -> str:
        body = base64.urlsafe_b64encode(
            json.dumps({**data, "exp": int(time.time()) + ttl}, separators=(",", ":")).encode()
        ).decode().rstrip("=")
        sig = hmac.new(self.key, body.encode(), hashlib.sha256).hexdigest()[:43]
        return f"{body}.{sig}"

    def unsign(self, value: str | None) -> dict | None:
        if not value or "." not in value:
            return None
        body, sig = value.rsplit(".", 1)
        expected = hmac.new(self.key, body.encode(), hashlib.sha256).hexdigest()[:43]
        if not hmac.compare_digest(sig, expected):
            return None
        try:
            data = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
        except Exception:
            return None
        if data.get("exp", 0) < time.time():
            return None
        return data

    def csrf_for(self, session_token: str) -> str:
        return hmac.new(self.key, b"csrf:" + session_token.encode(), hashlib.sha256).hexdigest()
