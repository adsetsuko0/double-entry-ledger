from __future__ import annotations

import base64

import pytest
from hypothesis import given
from hypothesis import strategies as st

from ledger.domain.errors import InvalidCursor
from ledger.services.pagination import MAX_ID, decode_cursor, encode_cursor


def b64(value: str) -> str:
    return base64.urlsafe_b64encode(value.encode()).decode().rstrip("=")


@given(st.integers(min_value=1, max_value=MAX_ID))
def test_cursor_round_trip(row_id: int) -> None:
    assert decode_cursor(encode_cursor(row_id)) == row_id


@given(st.text())
def test_arbitrary_text_is_decoded_or_rejected_cleanly(value: str) -> None:
    try:
        result = decode_cursor(value)
    except InvalidCursor:
        return
    assert 0 < result <= MAX_ID


@pytest.mark.parametrize(
    "cursor",
    [
        "",
        "!!!",
        b64("not json"),
        b64('{"x": 1}'),
        b64('{"id": 0}'),
        b64('{"id": -5}'),
        b64('{"id": "7"}'),
        b64('{"id": true}'),
        b64('{"id": 1.5}'),
        b64("[1]"),
        b64("7"),
        b64(f'{{"id": {MAX_ID + 1}}}'),
    ],
)
def test_malformed_cursors_are_rejected(cursor: str) -> None:
    with pytest.raises(InvalidCursor):
        decode_cursor(cursor)
