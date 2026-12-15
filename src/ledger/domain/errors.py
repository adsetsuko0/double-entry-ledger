"""Domain errors raised by the service layer.

They know nothing about HTTP; mapping to status codes lives in the api layer.
"""

from __future__ import annotations


class LedgerError(Exception):
    """Base class for all expected business errors."""

    code = "ledger_error"

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class AccountNotFound(LedgerError):
    code = "account_not_found"


class InsufficientFunds(LedgerError):
    code = "insufficient_funds"


class CurrencyMismatch(LedgerError):
    code = "currency_mismatch"


class InvalidAmount(LedgerError):
    code = "invalid_amount"


class SameAccountTransfer(LedgerError):
    code = "same_account_transfer"


class InvalidCurrency(LedgerError):
    code = "invalid_currency"


class IdempotencyKeyReused(LedgerError):
    code = "idempotency_key_reused"


class TransferNotFound(LedgerError):
    code = "transfer_not_found"


class AlreadyReversed(LedgerError):
    code = "already_reversed"


class TransferNotReversible(LedgerError):
    code = "transfer_not_reversible"


class HoldNotFound(LedgerError):
    code = "hold_not_found"


class HoldNotActive(LedgerError):
    code = "hold_not_active"


class InvalidCursor(LedgerError):
    code = "invalid_cursor"


class InvalidFilter(LedgerError):
    code = "invalid_filter"
