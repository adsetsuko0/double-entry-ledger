"""Opaque cursors for keyset pagination.

A cursor is the base64 form of {"id": N}: the id of the last row of the previous page.
It is not signed, because it carries nothing but an id and every request checks
access to the account again, so a forged cursor opens nothing.
"""

from __future__ import annotations

import base64
import binascii
import json

from ledger.domain.errors import InvalidCursor

MAX_ID = 9_223_372_036_854_775_807


def encode_cursor(row_id: int) -> str:
    raw = json.dumps({"id": row_id}, separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def decode_cursor(cursor: str) -> int:
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        data = json.loads(base64.b64decode(padded, altchars=b"-_", validate=True))
        row_id = data["id"]
    except (binascii.Error, ValueError, KeyError, TypeError) as exc:
        raise InvalidCursor("the cursor is invalid") from exc
    if type(row_id) is not int or not 0 < row_id <= MAX_ID:
        raise InvalidCursor("the cursor is invalid")
    return row_id
