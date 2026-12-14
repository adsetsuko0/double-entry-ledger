"""API key generation and hashing.

Keys are random (256 bits), so a fast hash is enough to store them safely; a slow
password hash would only add CPU cost to every request.
"""

from __future__ import annotations

import hashlib
import secrets

API_KEY_PREFIX = "lk_"


def generate_api_key() -> str:
    return API_KEY_PREFIX + secrets.token_urlsafe(32)


def hash_api_key(api_key: str) -> str:
    return hashlib.sha256(api_key.encode()).hexdigest()
